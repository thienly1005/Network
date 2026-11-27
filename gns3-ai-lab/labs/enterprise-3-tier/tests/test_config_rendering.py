"""
Tests for Jinja2 config rendering and safety validation.

These tests verify that config templates render correctly and
pass the safety classifier.
"""

from pathlib import Path

import pytest

from src.network.config.builder import ConfigBuilder, TopologySpec
from src.network.config.validator import ConfigValidator
from src.network.safety import SafetyLevel, get_classifier

TEMPLATES_DIR = Path(__file__).parent.parent.parent.parent / "src" / "network" / "config" / "templates"
TOPOLOGY_PATH = Path(__file__).parent.parent / "topology.yaml"


@pytest.fixture
def builder() -> ConfigBuilder:
    return ConfigBuilder(TEMPLATES_DIR)


@pytest.fixture
def validator() -> ConfigValidator:
    return ConfigValidator("cisco_ios")


@pytest.fixture
def topology_spec() -> TopologySpec:
    import yaml
    with open(TOPOLOGY_PATH) as f:
        raw = yaml.safe_load(f)
    return TopologySpec(**raw)


def test_render_all_configs(builder: ConfigBuilder, topology_spec: TopologySpec) -> None:
    """All node configs must render without template errors."""
    configs = builder.build_all(topology_spec.nodes)
    assert len(configs) == len(topology_spec.nodes)
    for name, config in configs.items():
        assert config, f"{name} config is empty"
        assert "hostname" in config, f"{name} config missing hostname"


def test_core_config_contains_bgp(builder: ConfigBuilder, topology_spec: TopologySpec) -> None:
    """Core router configs must contain BGP configuration."""
    configs = builder.build_all(topology_spec.nodes)
    core_config = configs.get("CORE-1", "")
    assert "router bgp" in core_config
    assert "neighbor" in core_config


def test_distribution_config_contains_ospf(builder: ConfigBuilder, topology_spec: TopologySpec) -> None:
    """Distribution router configs must contain OSPF multi-area."""
    configs = builder.build_all(topology_spec.nodes)
    dist_config = configs.get("DIST-1", "")
    assert "router ospf" in dist_config
    assert "area 0" in dist_config
    assert "area 10" in dist_config


def test_access_config_contains_vlans(builder: ConfigBuilder, topology_spec: TopologySpec) -> None:
    """Access switch configs must contain VLAN definitions."""
    configs = builder.build_all(topology_spec.nodes)
    access_config = configs.get("ACCESS-1", "")
    assert "vlan 10" in access_config
    assert "vlan 20" in access_config
    assert "vlan 99" in access_config


def test_no_unresolved_placeholders(builder: ConfigBuilder, topology_spec: TopologySpec) -> None:
    """No Jinja2 placeholders should remain after rendering."""
    configs = builder.build_all(topology_spec.nodes)
    for name, config in configs.items():
        assert "{{" not in config, f"{name} has unresolved placeholders"
        assert "}}" not in config, f"{name} has unresolved placeholders"


def test_safety_classifier_on_configs(builder: ConfigBuilder, topology_spec: TopologySpec) -> None:
    """Classify every command in every config - dangerous ones must be flagged."""
    classifier = get_classifier()
    configs = builder.build_all(topology_spec.nodes)
    dangerous_found = False
    for name, config in configs.items():
        for line in config.splitlines():
            line = line.strip()
            if not line or line.startswith("!"):
                continue
            cls = classifier.classify(line, "cisco_ios")
            if cls.level in [SafetyLevel.DANGEROUS, SafetyLevel.DESTRUCTIVE]:
                dangerous_found = True
                assert cls.requires_approval, f"{name}: {line} marked dangerous but not approval"
    # Our templates should contain some dangerous commands (e.g., no shutdown, interface)
    assert dangerous_found, "Expected some dangerous commands in configs"


def test_validator_passes(builder: ConfigBuilder, topology_spec: TopologySpec, validator: ConfigValidator) -> None:
    """All rendered configs must pass syntax validation."""
    configs = builder.build_all(topology_spec.nodes)
    for name, config in configs.items():
        result = validator.validate(config)
        assert result.is_valid, f"{name} validation failed: {result.errors}"