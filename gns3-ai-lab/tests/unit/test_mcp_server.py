"""MCP tools: registered set, no raw-config tool, and safety enforcement end to end."""

import json

import pytest

from src.config import reset_settings
from src.mcp_server import server
from src.network.drivers import NetworkDriver


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("GNS3AI_STATE_DIR", str(tmp_path / "state"))
    reset_settings()
    yield tmp_path
    reset_settings()


async def call(name, **args):
    result = await server.mcp.call_tool(name, args)
    if hasattr(result, "structured_content") and result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    text = "".join(getattr(c, "text", "") for c in result.content)
    return json.loads(text)


async def test_tool_surface_has_no_raw_config_or_approve_tool():
    names = {t.name for t in await server.mcp.list_tools()}
    assert {"device_show", "propose_change", "apply_change", "gns3_list_nodes"} <= names
    forbidden_words = ("approve", "send_config", "configure", "raw", "execute_command", "write")
    assert not [n for n in names if any(w in n for w in forbidden_words)]


async def test_propose_then_apply_without_approval_is_refused():
    r = await call(
        "propose_change", title="t", project_id="p1", device_commands={"R1": ["hostname X"]}
    )
    assert r["status"] == "PENDING_APPROVAL" and "approve" in r["next_step"]
    applied = await call("apply_change", change_id=r["change_id"])
    assert "error" in applied and "only APPROVED" in applied["error"]


async def test_propose_forbidden_returns_error():
    r = await call(
        "propose_change", title="t", project_id="p1", device_commands={"R1": ["rm -rf /"]}
    )
    assert "Forbidden" in r["error"]


async def test_classify_command_tool():
    r = await call("classify_command", command="reload")
    assert r["level"] == "DESTRUCTIVE"


async def test_device_show_blocks_non_readonly(monkeypatch):
    class Dev(NetworkDriver):
        def __init__(self):
            super().__init__("h", device_type="cisco_ios_telnet")
            self.ran = []

        async def connect(self): ...
        async def disconnect(self): ...
        async def _send_command(self, c):
            self.ran.append(c)
            return "out"

        async def send_config_commands(self, c): ...
        async def ping(self, t): ...
        async def check_routing_protocols(self): ...

    dev = Dev()

    async def fake_node_driver(client, project_id, node_name):
        return dev

    monkeypatch.setattr(server, "_node_driver", fake_node_driver)
    ok = await call("device_show", project_id="p", node_name="R1", command="show version")
    assert ok["output"] == "out"
    bad = await call("device_show", project_id="p", node_name="R1", command="configure terminal")
    assert "CommandBlockedError" in bad["error"]
    assert dev.ran == ["show version"]


async def test_stop_node_requires_confirm():
    r = await call("gns3_stop_node", project_id="p", node_name="R1")
    assert "confirm=True" in r["error"]


async def test_gns3_unreachable_is_reported_not_raised(monkeypatch):
    monkeypatch.setenv("GNS3AI_GNS3_URL", "http://127.0.0.1:9")
    reset_settings()
    r = await call("gns3_list_projects")
    assert "GNS3ConnectionError" in r["error"]


async def test_deploy_topology_file_dry_run(monkeypatch):
    from pathlib import Path

    async def fake_deploy_p2(client, **kwargs):
        return {
            "dry_run": True,
            "project": kwargs["project_name"],
            "nodes": [n.name for n in kwargs["nodes"]],
            "links": kwargs["links"],
        }

    monkeypatch.setattr(server, "deploy_phase2_topology", fake_deploy_p2)
    topo = Path(__file__).resolve().parents[2] / "labs" / "enterprise-3-tier" / "topology.yaml"
    res = await call("gns3_deploy_topology_file", topology_path=str(topo), dry_run=True)
    assert res["dry_run"] is True
    assert len(res["rendered_configs"]) == 8


async def test_device_config_diff(monkeypatch):
    from pathlib import Path

    class Dev(NetworkDriver):
        def __init__(self):
            super().__init__("h", device_type="cisco_ios_telnet")

        async def connect(self): ...
        async def disconnect(self): ...
        async def _send_command(self, c):
            return "hostname CORE-1\n"

        async def send_config_commands(self, c): ...
        async def ping(self, t): ...
        async def check_routing_protocols(self): ...

    async def fake_node_driver(client, project_id, node_name):
        return Dev()

    monkeypatch.setattr(server, "_node_driver", fake_node_driver)
    topo = Path(__file__).resolve().parents[2] / "labs" / "enterprise-3-tier" / "topology.yaml"
    res = await call(
        "device_config_diff",
        project_id="p1",
        node_name="CORE-1",
        topology_path=str(topo),
    )
    assert res["node"] == "CORE-1"
    assert res["has_diff"] is True
    assert "+router bgp 65001" in res["diff"]
