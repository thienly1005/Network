"""Nornir tasks for parallel configuration deployment, read-only show commands, and config diffs."""

from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence

from nornir.core import Nornir
from nornir.core.inventory import Inventory
from nornir.core.task import AggregatedResult, MultiResult, Result, Task
from nornir.plugins.runners import ThreadedRunner
from nornir_netmiko.tasks import netmiko_send_command, netmiko_send_config  # type: ignore[import-untyped]

from ..drivers.base import CommandBlockedError
from ..safety import SafetyLevel, get_classifier


def _strip_transport(platform: str | None) -> str:
    p = platform or "cisco_ios"
    return p.removesuffix("_telnet").removesuffix("_ssh")


def _validate_config_commands(
    commands: Sequence[str],
    platform: str | None,
    *,
    allow_dangerous: bool,
) -> None:
    classifier = get_classifier()
    vendor = _strip_transport(platform)
    for cmd in commands:
        res = classifier.classify(cmd, vendor)
        if res.level == SafetyLevel.FORBIDDEN:
            raise CommandBlockedError(
                f"Forbidden command {cmd!r} blocked [{res.level.value}]: {res.reason}"
            )
        if not allow_dangerous and res.requires_approval:
            raise CommandBlockedError(
                f"Command {cmd!r} requires approval [{res.level.value}]: {res.reason}"
            )


def _commands_for_host(
    host_name: str,
    commands: Sequence[str] | Mapping[str, Sequence[str]],
) -> list[str]:
    if isinstance(commands, Mapping):
        return list(commands.get(host_name, []))
    return list(commands)


def _push_host_config(
    task: Task,
    commands: Sequence[str] | Mapping[str, Sequence[str]],
) -> Result:
    cmds = _commands_for_host(task.host.name, commands)
    if not cmds:
        return Result(host=task.host, result="skipped (no commands)", changed=False)
    sub_result = task.run(task=netmiko_send_config, config_commands=cmds)
    return Result(host=task.host, result=sub_result.result, changed=True)


def deploy_configs_task(
    inventory: Inventory,
    commands: Sequence[str] | Mapping[str, Sequence[str]],
    *,
    dry_run: bool = True,
    allow_dangerous: bool = True,
    num_workers: int = 20,
) -> AggregatedResult:
    """Push configuration commands to devices in inventory via Nornir + Netmiko in parallel.

    ``commands`` can be either a shared list of CLI lines applied to every host, or a
    per-device mapping ``{device_name: [cmd, ...]}``.
    """
    for host_name, host in inventory.hosts.items():
        host_cmds = _commands_for_host(host_name, commands)
        _validate_config_commands(host_cmds, host.platform, allow_dangerous=allow_dangerous)

    if dry_run:
        agg = AggregatedResult("dry-run")
        for host_name, host in inventory.hosts.items():
            host_cmds = _commands_for_host(host_name, commands)
            mr = MultiResult(host_name)
            mr.append(
                Result(
                    host=host,
                    result=f"dry-run OK ({len(host_cmds)} command(s))",
                    changed=False,
                )
            )
            agg[host_name] = mr
        return agg

    nr = Nornir(inventory=inventory, runner=ThreadedRunner(num_workers=num_workers))
    return nr.run(task=_push_host_config, commands=commands)


def show_command_task(
    inventory: Inventory,
    command: str,
    *,
    num_workers: int = 20,
) -> AggregatedResult:
    """Run a read-only SAFE show command on all devices in parallel."""
    classifier = get_classifier()
    for host in inventory.hosts.values():
        res = classifier.classify(command, _strip_transport(host.platform))
        if res.level != SafetyLevel.SAFE:
            raise CommandBlockedError(
                f"Command {command!r} blocked on read-only path "
                f"[{res.level.value}]: {res.reason}"
            )

    nr = Nornir(inventory=inventory, runner=ThreadedRunner(num_workers=num_workers))
    return nr.run(task=netmiko_send_command, command_string=command)


def diff_config_task(
    inventory: Inventory,
    intended_configs: Mapping[str, str],
    *,
    num_workers: int = 20,
) -> dict[str, str]:
    """Compare live ``show running-config`` against intended configs in parallel."""
    results = show_command_task(inventory, "show running-config", num_workers=num_workers)
    diffs: dict[str, str] = {}
    for host_name, mr in results.items():
        if mr.failed:
            diffs[host_name] = f"ERROR: {mr.exception}"
            continue
        live_cfg = str(mr.result or "")
        intended_cfg = intended_configs.get(host_name, "")
        diff_lines = list(
            difflib.unified_diff(
                live_cfg.splitlines(),
                intended_cfg.splitlines(),
                fromfile=f"{host_name}:running-config",
                tofile=f"{host_name}:intended-config",
                lineterm="",
            )
        )
        diffs[host_name] = "\n".join(diff_lines) if diff_lines else "(no differences)"
    return diffs
