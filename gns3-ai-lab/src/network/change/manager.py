"""
Change management - propose -> human approval -> execute -> verify -> rollback.

Guarantees
----------
* Every command is classified up front; FORBIDDEN commands can never be proposed.
* Every change needs explicit human approval (``approve`` is a CLI action, the MCP server
  exposes no approve tool).
* Approval is bound to a SHA-256 of (devices, commands, rollback, verify): editing a change
  after approval invalidates it.
* The running-config of each device is backed up before anything is pushed.
* On any error / failed verification the rollback commands (if supplied) are pushed.
* Every step is appended to a JSONL audit log.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from ..drivers.base import NetworkDriver
from ..safety.classifier import CommandClassifier, SafetyLevel, get_classifier

DriverProvider = Callable[["ChangeRequest", str], Awaitable[NetworkDriver]]

_ID_RE = re.compile(r"^CR-[0-9A-F]{8}$")
# IOS-style CLI errors in the output of a config push
_CLI_ERROR_RE = re.compile(
    r"^\s*%\s*(Invalid input|Incomplete command|Ambiguous command|Unknown command|"
    r"Bad (mask|IP)|Cannot|Error)",
    re.IGNORECASE | re.MULTILINE,
)


class ChangeStatus(str, Enum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ROLLED_BACK = "ROLLED_BACK"
    REJECTED = "REJECTED"


class ChangePolicyError(ValueError):
    """The change violates policy (forbidden / unsafe command) and cannot be proposed."""


class ChangeStateError(RuntimeError):
    """Operation not valid in the change's current state."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class ChangeRequest:
    id: str = field(default_factory=lambda: f"CR-{uuid.uuid4().hex[:8].upper()}")
    title: str = ""
    description: str = ""
    author: str = "AI Agent"
    created_at: str = field(default_factory=_now)
    project_id: str = ""
    vendor: str = "cisco_ios"
    device_commands: dict[str, list[str]] = field(default_factory=dict)
    rollback_commands: dict[str, list[str]] = field(default_factory=dict)
    # [{"device": "R1", "command": "show ip ospf neighbor", "expect": "FULL"}]
    verify: list[dict[str, str]] = field(default_factory=list)
    classifications: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    highest_risk: str = SafetyLevel.SAFE.value
    status: ChangeStatus = ChangeStatus.PENDING_APPROVAL
    commands_hash: str = ""
    approved_hash: str = ""
    approved_by: str | None = None
    approved_at: str | None = None
    executed_at: str | None = None
    backups: dict[str, str] = field(default_factory=dict)
    validation_results: dict[str, Any] = field(default_factory=dict)
    audit_log: list[dict[str, str]] = field(default_factory=list)

    @property
    def target_devices(self) -> list[str]:
        return list(self.device_commands)

    def add_audit(self, action: str, details: str = "") -> None:
        self.audit_log.append({"timestamp": _now(), "action": action, "details": details})

    def compute_hash(self) -> str:
        payload = json.dumps(
            {
                "p": self.project_id,
                "v": self.vendor,
                "c": self.device_commands,
                "r": self.rollback_commands,
                "x": self.verify,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChangeRequest:
        data = dict(data)
        data["status"] = ChangeStatus(data.get("status", "PENDING_APPROVAL"))
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


class ChangeStore:
    """JSON-file persistence so approvals survive between processes (agent vs. CLI)."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def _path(self, change_id: str) -> Path:
        if not _ID_RE.match(change_id):
            raise ValueError(f"Invalid change id: {change_id!r}")
        return self.directory / f"{change_id}.json"

    def save(self, cr: ChangeRequest) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(cr.id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cr.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(path)

    def load(self, change_id: str) -> ChangeRequest:
        path = self._path(change_id)
        if not path.exists():
            raise KeyError(f"Change {change_id} not found")
        return ChangeRequest.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def list(self) -> list[ChangeRequest]:
        if not self.directory.exists():
            return []
        items = [
            ChangeRequest.from_dict(json.loads(p.read_text(encoding="utf-8")))
            for p in self.directory.glob("CR-*.json")
        ]
        return sorted(items, key=lambda c: c.created_at)


class ChangeManager:
    def __init__(
        self,
        store: ChangeStore,
        driver_provider: DriverProvider | None = None,
        backups_dir: Path | None = None,
        audit_log: Path | None = None,
        classifier: CommandClassifier | None = None,
    ):
        self.store = store
        self.driver_provider = driver_provider
        self.backups_dir = Path(backups_dir) if backups_dir else store.directory.parent / "backups"
        self.audit_path = Path(audit_log) if audit_log else store.directory.parent / "audit.jsonl"
        self.classifier = classifier or get_classifier()

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------

    def _audit(self, cr: ChangeRequest, action: str, details: str = "") -> None:
        cr.add_audit(action, details)
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.audit_path, "a", encoding="utf-8") as f:
            f.write(
                json.dumps({"ts": _now(), "change": cr.id, "action": action, "details": details})
                + "\n"
            )

    # ------------------------------------------------------------------
    # Propose / approve / reject
    # ------------------------------------------------------------------

    def create_change(
        self,
        title: str,
        description: str,
        device_commands: dict[str, list[str]],
        *,
        project_id: str = "",
        vendor: str = "cisco_ios",
        rollback_commands: dict[str, list[str]] | None = None,
        verify: list[dict[str, str]] | None = None,
        author: str = "AI Agent",
    ) -> ChangeRequest:
        """Validate, classify and persist a new change (status PENDING_APPROVAL)."""
        device_commands = {d: [c for c in cmds if c.strip()] for d, cmds in device_commands.items()}
        if not device_commands or not any(device_commands.values()):
            raise ChangePolicyError("A change needs at least one device with at least one command")
        rollback_commands = rollback_commands or {}
        verify = verify or []

        for check in verify:
            if not {"device", "command"} <= check.keys():
                raise ChangePolicyError("Each verify item needs 'device' and 'command'")
            if check["device"] not in device_commands:
                raise ChangePolicyError(f"verify device {check['device']!r} is not a change target")
            if self.classifier.classify(check["command"], vendor).level != SafetyLevel.SAFE:
                raise ChangePolicyError(f"verify command must be read-only: {check['command']!r}")

        cr = ChangeRequest(
            title=title,
            description=description,
            author=author,
            project_id=project_id,
            vendor=vendor,
            device_commands=device_commands,
            rollback_commands={d: list(c) for d, c in rollback_commands.items()},
            verify=[dict(v) for v in verify],
        )

        worst = SafetyLevel.SAFE
        forbidden: list[str] = []
        for dev, cmds in {
            **device_commands,
            **{f"{d} (rollback)": c for d, c in rollback_commands.items()},
        }.items():
            results = self.classifier.classify_batch(cmds, vendor)
            cr.classifications[dev] = [
                {
                    "command": r.command,
                    "level": r.level.value,
                    "reason": r.reason,
                    "requires_approval": r.requires_approval,
                    "rollback_hint": r.rollback_hint,
                    "impact_radius": r.impact_radius,
                }
                for r in results
            ]
            forbidden += [f"{dev}: {r.command!r} ({r.reason})" for r in results if r.blocked]
            level = self.classifier.get_highest_level(results)
            if CommandClassifier._severity(level) > CommandClassifier._severity(worst):
                worst = level
        if forbidden:
            raise ChangePolicyError(
                "Forbidden command(s) cannot be proposed: " + "; ".join(forbidden)
            )

        cr.highest_risk = worst.value
        cr.commands_hash = cr.compute_hash()
        self._audit(cr, "CREATED", f"by {author}; risk={cr.highest_risk}")
        self.store.save(cr)
        return cr

    def approve_change(self, change_id: str, approver: str) -> ChangeRequest:
        """Human approval. Binds the approval to the exact change contents."""
        cr = self.store.load(change_id)
        if cr.status != ChangeStatus.PENDING_APPROVAL:
            raise ChangeStateError(f"{change_id} is {cr.status.value}, cannot approve")
        if cr.compute_hash() != cr.commands_hash:
            raise ChangeStateError(f"{change_id} was modified after creation; refusing to approve")
        cr.status = ChangeStatus.APPROVED
        cr.approved_by = approver
        cr.approved_at = _now()
        cr.approved_hash = cr.commands_hash
        self._audit(cr, "APPROVED", f"by {approver}")
        self.store.save(cr)
        return cr

    def reject_change(self, change_id: str, reason: str = "") -> ChangeRequest:
        cr = self.store.load(change_id)
        if cr.status not in (ChangeStatus.PENDING_APPROVAL, ChangeStatus.APPROVED):
            raise ChangeStateError(f"{change_id} is {cr.status.value}, cannot reject")
        cr.status = ChangeStatus.REJECTED
        self._audit(cr, "REJECTED", reason)
        self.store.save(cr)
        return cr

    # ------------------------------------------------------------------
    # Execute
    # ------------------------------------------------------------------

    async def execute_change(self, change_id: str, dry_run: bool = False) -> ChangeRequest:
        """Execute an APPROVED change. Returns the updated request (check ``.status``)."""
        cr = self.store.load(change_id)
        if cr.status != ChangeStatus.APPROVED:
            raise ChangeStateError(f"{change_id} is {cr.status.value}; only APPROVED can run")
        if cr.approved_hash != cr.compute_hash():
            raise ChangeStateError(f"{change_id} contents changed since approval; re-propose it")
        for dev, cmds in cr.device_commands.items():
            for r in self.classifier.classify_batch(cmds, cr.vendor):
                if r.blocked:
                    raise ChangePolicyError(f"{dev}: {r.command!r} is now FORBIDDEN by policy")

        if dry_run:
            self._audit(cr, "DRY_RUN", "no device touched")
            self.store.save(cr)
            return cr
        if self.driver_provider is None:
            raise ChangeStateError("No driver_provider configured; cannot talk to devices")

        cr.status = ChangeStatus.EXECUTING
        self._audit(cr, "EXECUTION_STARTED")
        self.store.save(cr)

        pushed: list[str] = []
        drivers: dict[str, NetworkDriver] = {}
        try:
            # 1) backup everything first, so a failure leaves no device half-touched unseen
            for dev in cr.target_devices:
                drv = drivers[dev] = await self.driver_provider(cr, dev)
                before = await drv.get_running_config()
                cr.backups[dev] = str(self._write_backup(cr.id, dev, "before", before))
                self._audit(cr, "BACKUP", f"{dev} -> {cr.backups[dev]}")

            # 2) push
            for dev in cr.target_devices:
                pushed.append(dev)  # mark first: a failure mid-push still needs rollback
                out = await drivers[dev].send_config_commands(cr.device_commands[dev])
                self._audit(cr, "PUSHED", dev)
                if _CLI_ERROR_RE.search(out or ""):
                    raise RuntimeError(f"Device {dev} rejected a command:\n{out.strip()[:800]}")

            # 3) verify
            ok = await self._verify(cr, drivers)
            if not ok:
                raise RuntimeError("Post-change verification failed")

            for dev in cr.target_devices:
                after = await drivers[dev].get_running_config()
                self._write_backup(cr.id, dev, "after", after)

            cr.status = ChangeStatus.COMPLETED
            cr.executed_at = _now()
            self._audit(
                cr, "COMPLETED", "NOTE: running-config only; nothing saved to startup-config"
            )
        except Exception as exc:  # noqa: BLE001 - we must always attempt rollback
            self._audit(cr, "ERROR", f"{type(exc).__name__}: {exc}")
            await self._rollback(cr, pushed, drivers)
        finally:
            for drv in drivers.values():
                try:
                    await drv.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            self.store.save(cr)
        return cr

    async def _verify(self, cr: ChangeRequest, drivers: dict[str, NetworkDriver]) -> bool:
        all_ok = True
        results: dict[str, Any] = {}
        for i, check in enumerate(cr.verify, 1):
            out = await drivers[check["device"]].send_command(check["command"])
            expect = check.get("expect", "")
            passed = (expect in out) if expect else True
            results[f"{i}:{check['device']}:{check['command']}"] = {
                "passed": passed,
                "expect": expect,
                "output": out[-1500:],
            }
            all_ok = all_ok and passed
        cr.validation_results = results
        self._audit(cr, "VERIFY", "passed" if all_ok else "FAILED")
        return all_ok

    async def _rollback(
        self, cr: ChangeRequest, pushed: list[str], drivers: dict[str, NetworkDriver]
    ) -> None:
        if not pushed:
            cr.status = ChangeStatus.FAILED
            self._audit(cr, "FAILED", "nothing was pushed; devices untouched")
            return
        self._audit(cr, "ROLLBACK_STARTED")
        manual: list[str] = []
        for dev in reversed(pushed):
            cmds = cr.rollback_commands.get(dev)
            if not cmds:
                manual.append(dev)
                continue
            try:
                await drivers[dev].send_config_commands(cmds)
                self._audit(cr, "ROLLBACK_PUSHED", dev)
            except Exception as exc:  # noqa: BLE001
                manual.append(dev)
                self._audit(cr, "ROLLBACK_ERROR", f"{dev}: {exc}")
        if manual:
            cr.status = ChangeStatus.FAILED
            paths = {d: cr.backups.get(d, "?") for d in manual}
            self._audit(cr, "MANUAL_ROLLBACK_NEEDED", f"restore from backups: {paths}")
        else:
            cr.status = ChangeStatus.ROLLED_BACK
            self._audit(cr, "ROLLBACK_COMPLETED")

    def _write_backup(self, change_id: str, device: str, stage: str, text: str) -> Path:
        safe_dev = re.sub(r"[^A-Za-z0-9_.-]", "_", device)
        path = self.backups_dir / change_id / f"{safe_dev}.{stage}.cfg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------

    @staticmethod
    def format_summary(cr: ChangeRequest) -> str:
        lines = [
            "=" * 70,
            f"CHANGE REQUEST {cr.id}   status={cr.status.value}   risk={cr.highest_risk}",
            f"Title : {cr.title}",
            f"Author: {cr.author}    Project: {cr.project_id or '-'}",
        ]
        if cr.description:
            lines.append(f"Why   : {cr.description}")
        lines.append("=" * 70)
        for dev, items in cr.classifications.items():
            lines.append(f"\n[{dev}]")
            for it in items:
                lines.append(f"  [{it['level']:<11}] {it['command']}")
                if it["level"] != "SAFE":
                    lines.append(f"                 reason: {it['reason']}")
        if cr.verify:
            lines.append("\nVerification after push:")
            for v in cr.verify:
                lines.append(f"  {v['device']}: {v['command']}  expect '{v.get('expect', '')}'")
        if not cr.rollback_commands:
            lines.append(
                "\n!! No rollback commands supplied: failure => manual restore from backup."
            )
        lines.append("=" * 70)
        return "\n".join(lines)
