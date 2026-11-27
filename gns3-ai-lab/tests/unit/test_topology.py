import httpx
import pytest
import yaml
from pydantic import ValidationError

from src.gns3 import GNS3Client, GNS3Error, TopologySpec, deploy_topology

SPEC = yaml.safe_load("""
name: ospf-demo
nodes:
  - {name: R1, template: Cisco IOSv, x: -100}
  - {name: R2, template: Cisco IOSv, x: 100}
links:
  - ["R1:0/0", "R2:0/0"]
""")


class FakeGNS3:
    """Tiny in-memory GNS3 server behind httpx.MockTransport."""

    def __init__(self, projects=None):
        self.projects = projects or []
        self.log = []
        self.n = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        p, m = req.url.path, req.method
        self.log.append((m, p))
        if p == "/v2/templates":
            return httpx.Response(
                200, json=[{"template_id": "t1", "name": "Cisco IOSv", "template_type": "qemu"}]
            )
        if p == "/v2/projects" and m == "GET":
            return httpx.Response(200, json=self.projects)
        if p == "/v2/projects" and m == "POST":
            return httpx.Response(
                201, json={"project_id": "p1", "name": "ospf-demo", "status": "opened"}
            )
        if "/templates/" in p:
            self.n += 1
            return httpx.Response(
                201,
                json={
                    "node_id": f"n{self.n}",
                    "project_id": "p1",
                    "name": f"IOSv-{self.n}",
                    "compute_id": "local",
                    "status": "stopped",
                },
            )
        if m == "PUT" and "/nodes/" in p:
            nid = p.rsplit("/", 1)[1]
            import json

            return httpx.Response(
                200,
                json={
                    "node_id": nid,
                    "project_id": "p1",
                    "compute_id": "local",
                    "name": json.loads(req.content)["name"],
                    "status": "stopped",
                },
            )
        if p.endswith("/links"):
            return httpx.Response(201, json={"link_id": "l1", "project_id": "p1", "nodes": []})
        if p.endswith("/nodes/start"):
            return httpx.Response(204)
        return httpx.Response(404)


def test_spec_parsing_string_and_dict_ends():
    spec = TopologySpec(**{**SPEC, "links": [["R1:0/1", {"node": "R2", "adapter": 1, "port": 0}]]})
    a, b = spec.links[0]
    assert (a.node, a.adapter, a.port) == ("R1", 0, 1)
    assert (b.node, b.adapter, b.port) == ("R2", 1, 0)


def test_spec_rejects_bad_refs_and_duplicates():
    with pytest.raises(ValidationError):
        TopologySpec(**{**SPEC, "links": [["R1:0/0", "R9:0/0"]]})
    with pytest.raises(ValidationError):
        TopologySpec(**{**SPEC, "nodes": SPEC["nodes"] + [{"name": "R1", "template": "x"}]})
    with pytest.raises(ValidationError):
        TopologySpec(**{**SPEC, "links": [["R1-0-0", "R2:0/0"]]})


async def test_dry_run_creates_nothing():
    fake = FakeGNS3()
    async with GNS3Client("http://x", transport=httpx.MockTransport(fake)) as c:
        res = await deploy_topology(c, TopologySpec(**SPEC), dry_run=True)
    assert res["dry_run"] and len(res["nodes"]) == 2
    assert not any(m == "POST" for m, _ in fake.log)


async def test_deploy_creates_nodes_links_and_starts():
    fake = FakeGNS3()
    async with GNS3Client("http://x", transport=httpx.MockTransport(fake)) as c:
        res = await deploy_topology(c, TopologySpec(**SPEC), start=True)
    assert res["project_id"] == "p1" and set(res["node_ids"]) == {"R1", "R2"}
    posts = [p for m, p in fake.log if m == "POST"]
    assert posts.count("/v2/projects/p1/templates/t1") == 2
    assert "/v2/projects/p1/links" in posts and "/v2/projects/p1/nodes/start" in posts


async def test_missing_template_and_existing_project_fail():
    spec = TopologySpec(**{**SPEC, "nodes": [{"name": "R1", "template": "Nope"}], "links": []})
    async with GNS3Client("http://x", transport=httpx.MockTransport(FakeGNS3())) as c:
        with pytest.raises(GNS3Error, match="Templates not found"):
            await deploy_topology(c, spec)
    existing = [{"project_id": "p9", "name": "ospf-demo", "status": "opened"}]
    async with GNS3Client("http://x", transport=httpx.MockTransport(FakeGNS3(existing))) as c:
        with pytest.raises(GNS3Error, match="already exists"):
            await deploy_topology(c, TopologySpec(**SPEC))


def test_all_shipped_lab_topologies_are_valid():
    from pathlib import Path

    from src.gns3 import load_topology_spec

    files = sorted((Path(__file__).resolve().parents[2] / "labs").glob("*/topology.yaml"))
    assert files, "expected at least one lab topology"
    for f in files:
        try:
            load_topology_spec(f)
        except Exception as exc:
            raise AssertionError(f"Topology {f} is invalid: {exc}") from exc


def test_phase2_rejects_bad_link_refs():
    from src.gns3 import Phase2TopologySpec

    with pytest.raises(ValidationError):
        Phase2TopologySpec(
            project={"name": "bad"},
            nodes=[{"name": "R1", "template": "IOSv"}],
            links=[["R1:0/0", "R9:0/0"]],
        )


async def test_deploy_phase2_dry_run_and_create():
    from src.gns3 import Phase2TopologySpec, deploy_phase2_topology

    spec = Phase2TopologySpec(
        project={"name": "ospf-demo", "vendor": "cisco_ios"},
        nodes=[
            {"name": "R1", "template": "Cisco IOSv", "position": {"x": -100, "y": 0}},
            {"name": "R2", "template": "Cisco IOSv", "position": {"x": 100, "y": 0}},
        ],
        links=[["R1:GigabitEthernet0/0", "R2:GigabitEthernet0/0"]],
    )
    fake = FakeGNS3()
    async with GNS3Client("http://x", transport=httpx.MockTransport(fake)) as c:
        dry = await deploy_phase2_topology(
            c, spec.project["name"], spec.nodes, spec.links, dry_run=True
        )
        assert dry["dry_run"] is True and len(dry["nodes"]) == 2
        assert not any(m == "POST" for m, _ in fake.log)

        created = await deploy_phase2_topology(
            c, spec.project["name"], spec.nodes, spec.links, start=True
        )
        assert created["project_id"] == "p1"
        assert set(created["node_ids"]) == {"R1", "R2"}
