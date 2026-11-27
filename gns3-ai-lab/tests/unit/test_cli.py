"""Unit tests for the Typer CLI."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from src.cli.main import app
from src.config import reset_settings
from src.network.change import ChangeManager, ChangeStore

runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("GNS3AI_STATE_DIR", str(tmp_path / "state"))
    reset_settings()
    yield tmp_path
    reset_settings()


def test_version_and_safety_check():
    res = runner.invoke(app, ["version"])
    assert res.exit_code == 0
    assert "gns3-ai-lab" in res.stdout

    chk = runner.invoke(app, ["safety-check", "reload"])
    assert chk.exit_code == 0
    assert "DESTRUCTIVE" in chk.stdout


def test_topology_deploy_phase2_dry_run():
    yaml_path = ROOT / "labs" / "enterprise-3-tier" / "topology.yaml"
    res = runner.invoke(app, ["topology", "deploy", str(yaml_path), "--dry-run", "--push-configs"])
    assert res.exit_code == 0, res.stdout
    assert "Enterprise_3Tier_Lab" in res.stdout
    assert "Configs : 8 rendered" in res.stdout
    assert "Nornir dry-run: 8 host(s) validated" in res.stdout


def test_topology_deploy_phase1_dry_run(monkeypatch):
    async def fake_deploy(client, spec, **kwargs):
        return {"dry_run": True, "project": spec.name, "nodes": ["R1", "R2"], "links": []}

    monkeypatch.setattr("src.gns3.deploy_topology", fake_deploy)
    yaml_path = ROOT / "labs" / "ospf-basic" / "topology.yaml"
    res = runner.invoke(app, ["topology", "deploy", str(yaml_path), "--dry-run"])
    assert res.exit_code == 0, res.stdout
    assert "ospf-basic" in res.stdout


def test_apply_change_requires_approval_and_supports_dry_run(isolated_state):
    state_dir = isolated_state / "state"
    mgr = ChangeManager(
        ChangeStore(state_dir / "changes"),
        backups_dir=state_dir / "backups",
        audit_log=state_dir / "audit.jsonl",
    )
    cr = mgr.create_change(
        "test",
        "desc",
        {"R1": ["hostname R1"]},
        project_id="p1",
    )

    unapproved = runner.invoke(app, ["apply-change", cr.id, "--dry-run"])
    assert unapproved.exit_code == 1
    assert "only APPROVED" in unapproved.stdout

    mgr.approve_change(cr.id, "alice")
    dry = runner.invoke(app, ["apply-change", cr.id, "--dry-run"])
    assert dry.exit_code == 0, dry.stdout
    assert f"Change {cr.id}: status=APPROVED" in dry.stdout
