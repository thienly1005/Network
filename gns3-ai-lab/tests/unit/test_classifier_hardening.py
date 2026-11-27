"""Fail-closed behaviour and bypass attempts for the safety classifier."""

import pytest

from src.network.safety import SafetyLevel, get_classifier
from src.network.safety.classifier import CommandClassifier


@pytest.fixture
def clf():
    return get_classifier()


@pytest.mark.parametrize(
    "cmd",
    [
        "show running-config",
        "sh ip int br",
        "show ip interface brief | include shutdown",
        "show reload",
        "show logging | include clear",
        "ping 10.0.0.1",
        "traceroute 10.0.0.1",
        "display ip routing-table",
    ],
)
def test_read_only_commands_are_safe(clf, cmd):
    assert clf.classify(cmd, "cisco_ios").level == SafetyLevel.SAFE


@pytest.mark.parametrize(
    "cmd",
    [
        "ip address 10.0.0.1 255.255.255.0",  # unknown -> fail closed
        "hostname R1",
        "interface gi0/0",
        "somethingweird foo",
    ],
)
def test_unknown_commands_fail_closed(clf, cmd):
    r = clf.classify(cmd, "cisco_ios")
    assert r.level == SafetyLevel.DANGEROUS
    assert r.requires_approval


@pytest.mark.parametrize(
    "cmd",
    [
        "show version; reload",
        "show version\nconfigure terminal",
        "show clock && write erase",
        "ping 1.1.1.1 || reload",
    ],
)
def test_compound_commands_take_worst_part(clf, cmd):
    r = clf.classify(cmd, "cisco_ios")
    assert r.level in (SafetyLevel.DANGEROUS, SafetyLevel.DESTRUCTIVE)


def test_output_redirect_is_not_safe(clf):
    assert (
        clf.classify("show tech-support | redirect flash:x.txt", "cisco_ios").level
        != SafetyLevel.SAFE
    )


def test_negation_dangerous(clf):
    r = clf.classify("no ip routing", "cisco_ios")
    assert r.level == SafetyLevel.DANGEROUS


@pytest.mark.parametrize("cmd", ["clear ip ospf process", "clear counters", "write memory", "wr"])
def test_state_changing_dangerous(clf, cmd):
    assert clf.classify(cmd, "cisco_ios").level == SafetyLevel.DANGEROUS


@pytest.mark.parametrize(
    "cmd", ["reload", "write erase", "erase startup-config", "delete flash:config.text"]
)
def test_destructive(clf, cmd):
    assert clf.classify(cmd, "cisco_ios").level == SafetyLevel.DESTRUCTIVE


def test_forbidden_host_ops(clf):
    r = clf.classify("rm -rf /", "generic")
    assert r.level == SafetyLevel.FORBIDDEN and r.blocked


def test_case_and_whitespace_insensitive(clf):
    assert clf.classify("  RELOAD   ", "cisco_ios").level == SafetyLevel.DESTRUCTIVE
    assert clf.classify("SHOW   VERSION", "cisco_ios").level == SafetyLevel.SAFE


def test_empty_command_does_not_crash_and_is_not_safe(clf):
    for empty in ("", "   ", ";"):
        assert clf.classify(empty).level == SafetyLevel.CAUTION


def test_yaml_patterns_only_raise_severity(tmp_path):
    cfg = tmp_path / "p.yaml"
    cfg.write_text(
        "patterns:\n"
        "  FORBIDDEN:\n    - {pattern: '\\bsecret-thing\\b', description: custom forbidden}\n"
        "  SAFE:\n    - {pattern: '.*', description: would make everything safe}\n"
        "  DANGEROUS:\n    - {pattern: '(', description: broken regex is skipped}\n",
        encoding="utf-8",
    )
    c = CommandClassifier(cfg)
    assert c.classify("secret-thing now").level == SafetyLevel.FORBIDDEN
    assert c.classify("hostname R9").level == SafetyLevel.DANGEROUS  # SAFE '.*' ignored


def test_repo_yaml_loads_and_vendor_patterns_apply():
    c = get_classifier()
    assert c.custom_patterns, "default .cline/forbidden_patterns.yaml should be loaded"
    assert c.classify("router bgp 65000", "cisco_ios").level == SafetyLevel.DANGEROUS
