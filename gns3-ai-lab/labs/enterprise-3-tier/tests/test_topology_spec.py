"""
Tests for topology YAML parsing and validation.

These tests verify that the declarative topology spec is well-formed
before any deployment to GNS3.
"""

from pathlib import Path

import pytest

from src.network.config.builder import TopologySpec

TOPOLOGY_PATH = Path(__file__).parent.parent / "topology.yaml"


@pytest.fixture
def topology_spec() -> TopologySpec:
    import yaml
    with open(TOPOLOGY_PATH) as f:
        raw = yaml.safe_load(f)
    return TopologySpec(**raw)


def test_topology_parses(topology_spec: TopologySpec) -> None:
    """Topology YAML must parse into TopologySpec without errors."""
    assert topology_spec.project["name"] == "Enterprise_3Tier_Lab"
    assert topology_spec.project["vendor"] == "cisco_ios"


def test_node_count(topology_spec: TopologySpec) -> None:
    """Expected 8 nodes: 2 core + 2 dist + 4 access."""
    assert len(topology_spec.nodes) == 8


def test_core_nodes(topology_spec: TopologySpec) -> None:
    """Core layer has exactly 2 routers."""
    cores = [n for n in topology_spec.nodes if n.name.startswith("CORE-")]
    assert len(cores) == 2
    for core in cores:
        assert core.template == "IOU_L3_Router"
        assert core.config_template == "cisco/ios/core.j2"


def test_distribution_nodes(topology_spec: TopologySpec) -> None:
    """Distribution layer has exactly 2 routers."""
    dists = [n for n in topology_spec.nodes if n.name.startswith("DIST-")]
    assert len(dists) == 2
    for dist in dists:
        assert dist.template == "IOU_L3_Router"
        assert dist.config_template == "cisco/ios/distribution.j2"


def test_access_nodes(topology_spec: TopologySpec) -> None:
    """Access layer has exactly 4 switches."""
    accesses = [n for n in topology_spec.nodes if n.name.startswith("ACCESS-")]
    assert len(accesses) == 4
    for acc in accesses:
        assert acc.template == "IOU_L2_Switch"
        assert acc.config_template == "cisco/ios/access.j2"


def test_link_count(topology_spec: TopologySpec) -> None:
    """Expected links: 1 core-core + 4 core-dist + 4 dist-access = 9 links."""
    assert len(topology_spec.links) == 9


def test_no_duplicate_node_names(topology_spec: TopologySpec) -> None:
    """All node names must be unique."""
    names = [n.name for n in topology_spec.nodes]
    assert len(names) == len(set(names))


def test_variables_have_required_fields(topology_spec: TopologySpec) -> None:
    """Every node's variables must contain hostname. L3 routers must have loopback_ip."""
    for node in topology_spec.nodes:
        assert "hostname" in node.variables, f"{node.name} missing hostname"
        # Only L3 routers need loopback_ip; L2 switches do not
        if node.template == "IOU_L3_Router":
            assert "loopback_ip" in node.variables, f"{node.name} missing loopback_ip"