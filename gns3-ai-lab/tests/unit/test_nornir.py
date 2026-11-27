"""Unit tests for Nornir inventory and parallel tasks."""

from pathlib import Path

import pytest
from nornir.core.task import Result

from src.config import Settings
from src.gns3 import GNS3Node, GNS3NodeStatus, Phase2TopologySpec
from src.network.drivers.base import CommandBlockedError
from src.network.nornir import (
    deploy_configs_task,
    diff_config_task,
    inventory_from_gns3_nodes,
    inventory_from_topology,
    show_command_task,
)

ENTERPRISE_YAML = Path(__file__).resolve().parents[2] / "labs" / "enterprise-3-tier" / "topology.yaml"


def test_inventory_from_phase2_topology():
    spec = Phase2TopologySpec.from_yaml(ENTERPRISE_YAML)
    settings = Settings(gns3_url="http://10.20.30.40:3080", device_type="cisco_ios_telnet")
    inv = inventory_from_topology(spec, settings)
    assert len(inv.hosts) == 8
    assert inv.hosts["CORE-1"].hostname == "10.20.30.40"
    assert inv.hosts["CORE-1"].port == 23
    assert inv.hosts["CORE-1"].data["variables"]["asn"] == 65001


def test_inventory_from_phase2_uses_mgmt_ip_if_present():
    spec = Phase2TopologySpec(
        project={"name": "mgmt-test"},
        nodes=[
            {
                "name": "R1",
                "template": "IOSv",
                "variables": {"mgmt_ip": "192.168.1.10", "mgmt_port": 2222},
            }
        ],
    )
    inv = inventory_from_topology(spec, Settings())
    assert inv.hosts["R1"].hostname == "192.168.1.10"
    assert inv.hosts["R1"].port == 2222


def test_inventory_from_gns3_nodes_resolves_console_and_wildcard():
    settings = Settings(gns3_url="http://192.168.56.10:3080", device_secret="enablepw")
    nodes = [
        GNS3Node(
            node_id="n1",
            project_id="p1",
            name="R1",
            status=GNS3NodeStatus.STARTED,
            console=5001,
            console_host="0.0.0.0",
        ),
        {"node_id": "n2", "name": "R2", "console": 5002, "console_host": "127.0.0.1"},
    ]
    inv = inventory_from_gns3_nodes(nodes, settings, node_variables={"R1": {"asn": 65001}})
    assert inv.hosts["R1"].hostname == "192.168.56.10"
    assert inv.hosts["R1"].port == 5001
    assert inv.hosts["R1"].data["variables"]["asn"] == 65001
    assert inv.hosts["R1"].connection_options["netmiko"].extras == {"secret": "enablepw"}
    assert inv.hosts["R2"].hostname == "127.0.0.1"
    assert inv.hosts["R2"].port == 5002


def test_inventory_from_gns3_nodes_requires_console():
    with pytest.raises(ValueError, match="no console port"):
        inventory_from_gns3_nodes([{"name": "R1", "console": None}], Settings())


def test_deploy_configs_dry_run_and_safety_enforcement():
    inv = inventory_from_topology(["R1", "R2"], Settings())
    res = deploy_configs_task(
        inv,
        {"R1": ["hostname R1"], "R2": ["hostname R2", "no ip domain-lookup"]},
        dry_run=True,
    )
    assert set(res.keys()) == {"R1", "R2"}
    assert "1 command(s)" in str(res["R1"][0].result)
    assert "2 command(s)" in str(res["R2"][0].result)

    with pytest.raises(CommandBlockedError, match="Forbidden"):
        deploy_configs_task(inv, ["rm -rf /"], dry_run=True)

    with pytest.raises(CommandBlockedError, match="requires approval"):
        deploy_configs_task(inv, ["hostname R1"], dry_run=True, allow_dangerous=False)


def test_deploy_configs_parallel_execution(monkeypatch):
    from src.network.nornir import tasks

    pushed: dict[str, list[str]] = {}

    def fake_send_config(task, config_commands):
        pushed[task.host.name] = list(config_commands)
        return Result(host=task.host, result="configured", changed=True)

    monkeypatch.setattr(tasks, "netmiko_send_config", fake_send_config)
    inv = inventory_from_topology(["R1", "R2"], Settings())
    res = deploy_configs_task(
        inv,
        {"R1": ["hostname R1"], "R2": ["hostname R2"]},
        dry_run=False,
    )
    assert not res.failed
    assert pushed == {"R1": ["hostname R1"], "R2": ["hostname R2"]}


def test_show_command_task_safety_and_execution(monkeypatch):
    from src.network.nornir import tasks

    ran: list[tuple[str, str]] = []

    def fake_send_command(task, command_string):
        ran.append((task.host.name, command_string))
        return Result(host=task.host, result=f"{task.host.name} output")

    monkeypatch.setattr(tasks, "netmiko_send_command", fake_send_command)
    inv = inventory_from_topology(["R1", "R2"], Settings())

    with pytest.raises(CommandBlockedError):
        show_command_task(inv, "configure terminal")
    assert ran == []

    res = show_command_task(inv, "show version")
    assert not res.failed
    assert dict(ran) == {"R1": "show version", "R2": "show version"}


def test_diff_config_task(monkeypatch):
    from src.network.nornir import tasks

    def fake_send_command(task, command_string):
        cfg = "hostname R1\ninterface Loopback0\n" if task.host.name == "R1" else "hostname R2\n"
        return Result(host=task.host, result=cfg)

    monkeypatch.setattr(tasks, "netmiko_send_command", fake_send_command)
    inv = inventory_from_topology(["R1", "R2"], Settings())
    diffs = diff_config_task(
        inv,
        {
            "R1": "hostname R1\ninterface Loopback0\n",
            "R2": "hostname R2\nno ip domain-lookup\n",
        },
    )
    assert diffs["R1"] == "(no differences)"
    assert "+no ip domain-lookup" in diffs["R2"]
