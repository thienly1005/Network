import json

import pytest

from src.network.change import (
    ChangeManager,
    ChangePolicyError,
    ChangeStateError,
    ChangeStatus,
    ChangeStore,
)
from src.network.drivers import NetworkDriver


class FakeDevice(NetworkDriver):
    """In-memory 'router': tracks config lines, can be told to fail."""

    def __init__(self, name, *, push_output="", show_outputs=None, fail_push_times=0):
        super().__init__("h", device_type="cisco_ios", name=name)
        self.config = ["hostname " + name]
        self.pushes = []
        self.push_output = push_output
        self.show_outputs = show_outputs or {}
        self.fail_push_times = fail_push_times
        self.disconnected = False

    async def connect(self): ...
    async def disconnect(self):
        self.disconnected = True

    async def _send_command(self, command):
        if command == "show running-config":
            return "\n".join(self.config)
        return self.show_outputs.get(command, "")

    async def send_config_commands(self, commands):
        self.pushes.append(list(commands))
        if self.fail_push_times:
            self.fail_push_times -= 1
            raise ConnectionError("device went away")
        self.config.extend(commands)
        return self.push_output

    async def ping(self, target):
        return True

    async def check_routing_protocols(self):
        return {}


@pytest.fixture
def env(tmp_path):
    devices = {"R1": FakeDevice("R1"), "R2": FakeDevice("R2")}

    async def provider(cr, dev):
        return devices[dev]

    mgr = ChangeManager(
        ChangeStore(tmp_path / "changes"),
        provider,
        backups_dir=tmp_path / "backups",
        audit_log=tmp_path / "audit.jsonl",
    )
    return mgr, devices, tmp_path


def propose(mgr, **kw):
    args = dict(
        title="loopbacks",
        description="test",
        project_id="p1",
        device_commands={"R1": ["interface lo0", "ip address 1.1.1.1 255.255.255.255"]},
        rollback_commands={"R1": ["no interface lo0"]},
    )
    args.update(kw)
    return mgr.create_change(**args)


def test_create_classifies_and_requires_approval(env):
    mgr, _, _ = env
    cr = propose(mgr)
    assert cr.status == ChangeStatus.PENDING_APPROVAL
    assert cr.highest_risk == "DANGEROUS"
    assert mgr.store.load(cr.id).commands_hash == cr.commands_hash


def test_forbidden_and_bad_verify_are_refused(env):
    mgr, _, _ = env
    with pytest.raises(ChangePolicyError, match="Forbidden"):
        propose(mgr, device_commands={"R1": ["rm -rf /"]})
    with pytest.raises(ChangePolicyError, match="read-only"):
        propose(mgr, verify=[{"device": "R1", "command": "reload"}])
    with pytest.raises(ChangePolicyError, match="not a change target"):
        propose(mgr, verify=[{"device": "R9", "command": "show version"}])
    with pytest.raises(ChangePolicyError):
        propose(mgr, device_commands={})


def test_invalid_change_id_cannot_traverse(env):
    mgr, _, _ = env
    with pytest.raises(ValueError):
        mgr.store.load("../../etc/passwd")


async def test_cannot_execute_without_approval(env):
    mgr, devs, _ = env
    cr = propose(mgr)
    with pytest.raises(ChangeStateError, match="only APPROVED"):
        await mgr.execute_change(cr.id)
    assert devs["R1"].pushes == []


async def test_happy_path_backup_push_verify(env):
    mgr, devs, tmp = env
    devs["R1"].show_outputs["show ip interface brief"] = "Loopback0 1.1.1.1 up"
    cr = propose(
        mgr, verify=[{"device": "R1", "command": "show ip interface brief", "expect": "1.1.1.1"}]
    )
    mgr.approve_change(cr.id, "alice")
    done = await mgr.execute_change(cr.id)
    assert done.status == ChangeStatus.COMPLETED
    assert devs["R1"].pushes == [["interface lo0", "ip address 1.1.1.1 255.255.255.255"]]
    assert (tmp / "backups" / cr.id / "R1.before.cfg").read_text() == "hostname R1"
    assert "ip address 1.1.1.1" in (tmp / "backups" / cr.id / "R1.after.cfg").read_text()
    assert devs["R1"].disconnected
    assert mgr.store.load(cr.id).status == ChangeStatus.COMPLETED
    actions = [
        json.loads(line)["action"] for line in (tmp / "audit.jsonl").read_text().splitlines()
    ]
    assert actions[0] == "CREATED" and "APPROVED" in actions and actions[-1] == "COMPLETED"
    with pytest.raises(ChangeStateError):  # cannot run twice
        await mgr.execute_change(cr.id)


async def test_tampering_after_approval_is_detected(env):
    mgr, devs, _ = env
    cr = propose(mgr)
    mgr.approve_change(cr.id, "alice")
    stored = mgr.store.load(cr.id)
    stored.device_commands["R1"].append("hostname EVIL")  # attacker edits JSON on disk
    mgr.store.save(stored)
    with pytest.raises(ChangeStateError, match="changed since approval"):
        await mgr.execute_change(cr.id)
    assert devs["R1"].pushes == []


async def test_dry_run_touches_nothing(env):
    mgr, devs, _ = env
    cr = propose(mgr)
    mgr.approve_change(cr.id, "alice")
    res = await mgr.execute_change(cr.id, dry_run=True)
    assert res.status == ChangeStatus.APPROVED and devs["R1"].pushes == []


async def test_verify_failure_triggers_rollback(env):
    mgr, devs, _ = env
    cr = propose(
        mgr, verify=[{"device": "R1", "command": "show ip ospf neighbor", "expect": "FULL"}]
    )
    mgr.approve_change(cr.id, "alice")
    done = await mgr.execute_change(cr.id)
    assert done.status == ChangeStatus.ROLLED_BACK
    assert devs["R1"].pushes[-1] == ["no interface lo0"]


async def test_cli_error_in_output_is_a_failure(env):
    mgr, devs, _ = env
    devs["R1"].push_output = "% Invalid input detected at '^' marker."
    cr = propose(mgr)
    mgr.approve_change(cr.id, "alice")
    done = await mgr.execute_change(cr.id)
    assert done.status == ChangeStatus.ROLLED_BACK
    assert any(a["action"] == "ERROR" for a in done.audit_log)


async def test_failure_without_rollback_commands_asks_for_manual_restore(env):
    mgr, devs, _ = env
    devs["R1"].fail_push_times = 1
    cr = propose(mgr, rollback_commands={})
    mgr.approve_change(cr.id, "alice")
    done = await mgr.execute_change(cr.id)
    assert done.status == ChangeStatus.FAILED
    assert any(a["action"] == "MANUAL_ROLLBACK_NEEDED" for a in done.audit_log)
    assert "R1" in done.backups


async def test_multi_device_failure_rolls_back_already_pushed_devices(env):
    mgr, devs, _ = env
    devs["R2"].fail_push_times = 1
    cr = propose(
        mgr,
        device_commands={"R1": ["hostname A"], "R2": ["hostname B"]},
        rollback_commands={"R1": ["hostname R1"], "R2": ["hostname R2"]},
    )
    mgr.approve_change(cr.id, "alice")
    done = await mgr.execute_change(cr.id)
    assert done.status == ChangeStatus.ROLLED_BACK
    assert devs["R1"].pushes == [["hostname A"], ["hostname R1"]]


async def test_backup_failure_means_nothing_is_pushed(env):
    mgr, devs, _ = env

    async def boom():
        raise ConnectionError("no console")

    devs["R2"].get_running_config = boom
    cr = propose(mgr, device_commands={"R1": ["hostname A"], "R2": ["hostname B"]})
    mgr.approve_change(cr.id, "alice")
    done = await mgr.execute_change(cr.id)
    assert done.status == ChangeStatus.FAILED
    assert devs["R1"].pushes == [] and devs["R2"].pushes == []


def test_reject_and_state_rules(env):
    mgr, _, _ = env
    cr = propose(mgr)
    mgr.reject_change(cr.id, "nope")
    with pytest.raises(ChangeStateError):
        mgr.approve_change(cr.id, "alice")
