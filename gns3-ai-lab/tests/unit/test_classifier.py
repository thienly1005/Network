"""
Unit tests for Command Safety Classifier.
"""

import pytest

from src.network.safety import SafetyLevel, get_classifier


@pytest.fixture
def classifier():
    return get_classifier()


def test_safe_command(classifier):
    """Read-only commands should be SAFE."""
    result = classifier.classify("show ip route", "cisco_ios")
    assert result.level == SafetyLevel.SAFE
    assert not result.requires_approval


def test_ping_safe(classifier):
    """Ping should be SAFE."""
    result = classifier.classify("ping 8.8.8.8", "cisco_ios")
    assert result.level == SafetyLevel.SAFE


def test_configure_dangerous(classifier):
    """configure terminal should be DANGEROUS."""
    result = classifier.classify("configure terminal", "cisco_ios")
    assert result.level == SafetyLevel.DANGEROUS
    assert result.requires_approval


def test_reload_destructive(classifier):
    """reload should be DESTRUCTIVE."""
    result = classifier.classify("reload", "cisco_ios")
    assert result.level == SafetyLevel.DESTRUCTIVE
    assert result.requires_approval


def test_erase_destructive(classifier):
    """write erase should be DESTRUCTIVE."""
    result = classifier.classify("write erase", "cisco_ios")
    assert result.level == SafetyLevel.DESTRUCTIVE


def test_shutdown_dangerous(classifier):
    """shutdown should be DANGEROUS."""
    result = classifier.classify("shutdown", "cisco_ios")
    assert result.level == SafetyLevel.DANGEROUS


def test_debug_caution(classifier):
    """debug should be CAUTION."""
    result = classifier.classify("debug ip packet", "cisco_ios")
    assert result.level == SafetyLevel.CAUTION


def test_vendor_specific_cisco_ios(classifier):
    """Cisco-specific dangerous patterns should be detected."""
    result = classifier.classify("router bgp 65001", "cisco_ios")
    assert result.level == SafetyLevel.DANGEROUS


def test_batch_classification(classifier):
    """Batch classification should return highest level."""
    commands = ["show ip route", "configure terminal", "reload"]
    results = classifier.classify_batch(commands, "cisco_ios")
    assert len(results) == 3
    highest = classifier.get_highest_level(results)
    assert highest == SafetyLevel.DESTRUCTIVE


def test_rollback_hint(classifier):
    """Dangerous commands should have rollback hints."""
    result = classifier.classify("shutdown", "cisco_ios")
    assert result.rollback_hint is not None
    assert "no shutdown" in result.rollback_hint


def test_impact_radius(classifier):
    """Routing changes should have AS-level impact."""
    result = classifier.classify("router ospf 1", "cisco_ios")
    assert result.impact_radius == "autonomous_system"
