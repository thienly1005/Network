"""
CLI entry point for GNS3 AI Lab.

    python -m src.cli.main doctor
    python -m src.cli.main safety-check "configure terminal" --vendor cisco_ios
    python -m src.cli.main topology deploy labs/ospf-basic/topology.yaml --dry-run
    python -m src.cli.main topology deploy labs/enterprise-3-tier/topology.yaml --dry-run
    python -m src.cli.main changes
    python -m src.cli.main show-change CR-ABCD1234
    python -m src.cli.main approve CR-ABCD1234        # human approval (interactive terminal only)
    python -m src.cli.main apply-change CR-ABCD1234
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path
from typing import Any

import anyio
import typer
from rich.console import Console

from .. import __version__


def _run_async(func: Any) -> Any:
    """Run an async function safely, even inside an existing event loop (Typer)."""
    return anyio.run(func)


app = typer.Typer(
    name="gns3-ai-lab",
    help="AI-powered network lab automation with GNS3",
    no_args_is_help=True,
)
topology_app = typer.Typer(help="Declarative topology commands", no_args_is_help=True)
app.add_typer(topology_app, name="topology")
console = Console()


def _manager():
    from ..config import get_settings
    from ..gns3 import GNS3Client, GNS3Error
    from ..network.change import ChangeManager, ChangeStore
    from ..network.drivers.factory import driver_for_node

    s = get_settings()

    async def _driver_provider(cr: Any, device: str):
        async with GNS3Client(s.gns3_url, s.gns3_user, s.gns3_password) as client:
            node = await client.get_node_by_name(cr.project_id, device)
            if node is None:
                raise GNS3Error(f"Node {device!r} not found in project {cr.project_id}")
            return driver_for_node(client, node, s)

    return ChangeManager(
        ChangeStore(s.changes_dir),
        driver_provider=_driver_provider,
        backups_dir=s.backups_dir,
        audit_log=s.audit_log,
    )


@app.command()
def version() -> None:
    """Show version information."""
    console.print(f"gns3-ai-lab v{__version__}")


@app.command()
def doctor() -> None:
    """Check configuration and GNS3 connectivity."""
    from ..config import get_settings
    from ..gns3 import GNS3Client, GNS3Error

    s = get_settings()
    console.print(f"GNS3 URL     : {s.gns3_url}")
    console.print(f"Device type  : {s.device_type}")
    console.print(f"State dir    : {s.state_dir.resolve()}")

    async def _run() -> None:
        async with GNS3Client(s.gns3_url, s.gns3_user, s.gns3_password, timeout=5) as c:
            v = await c.get_version()
            projects = await c.list_projects()
            console.print(
                f"[green]OK[/green] GNS3 server {v.get('version')}, {len(projects)} project(s)"
            )

    try:
        _run_async(_run)
    except GNS3Error as exc:
        console.print(f"[red]FAIL[/red] {exc}")
        raise typer.Exit(1) from exc


@app.command()
def safety_check(
    command: str = typer.Argument(..., help="Command to classify"),
    vendor: str = typer.Option("cisco_ios", help="cisco_ios, cisco_nxos, juniper_junos, generic"),
) -> None:
    """Classify a command's safety level."""
    from ..network.safety import SafetyLevel, get_classifier

    result = get_classifier().classify(command, vendor)
    color = {
        SafetyLevel.SAFE: "green",
        SafetyLevel.CAUTION: "yellow",
        SafetyLevel.DANGEROUS: "dark_orange",
        SafetyLevel.DESTRUCTIVE: "red",
        SafetyLevel.FORBIDDEN: "bold red",
    }[result.level]
    console.print(f"\nCommand : {result.command}")
    console.print(f"Vendor  : {vendor}")
    console.print(f"Level   : [{color}]{result.level.value}[/{color}]")
    console.print(f"Reason  : {result.reason}")
    console.print(f"Approval: {result.requires_approval}")
    if result.rollback_hint:
        console.print(f"Rollback: {result.rollback_hint}")
    if result.impact_radius:
        console.print(f"Impact  : {result.impact_radius}")
    console.print()


@app.command()
def list_projects() -> None:
    """List GNS3 projects."""
    from ..config import get_settings
    from ..gns3 import GNS3Client

    s = get_settings()

    async def _run() -> None:
        async with GNS3Client(s.gns3_url, s.gns3_user, s.gns3_password) as c:
            for p in await c.list_projects():
                console.print(f"  {p.name}  [{p.status}]  {p.project_id}")

    _run_async(_run)


@topology_app.command("deploy")
def topology_deploy(
    file: Path = typer.Argument(..., exists=True, readable=True, help="topology YAML"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Validate and show the plan only"),
    start: bool = typer.Option(False, "--start", help="Start all nodes after creating"),
    reuse: bool = typer.Option(False, "--reuse", help="Reuse an existing project of the same name"),
    push_configs: bool = typer.Option(
        False,
        "--push-configs",
        help="Push rendered configs in parallel via Nornir (requires human confirmation)",
    ),
) -> None:
    """Create a GNS3 project from a Phase 1 or Phase 2 declarative topology YAML file."""
    from ..config import get_settings
    from ..gns3 import (
        GNS3Client,
        GNS3Error,
        Phase2TopologySpec,
        deploy_phase2_topology,
        deploy_topology,
        load_topology_spec,
    )
    from ..network.config.builder import ConfigBuilder
    from ..network.config.validator import ConfigValidator
    from ..network.nornir import (
        deploy_configs_task,
        inventory_from_gns3_nodes,
        inventory_from_topology,
    )
    from ..network.safety import get_classifier

    s = get_settings()
    spec = load_topology_spec(file)

    if not isinstance(spec, Phase2TopologySpec):
        async def _run_p1() -> dict[str, Any]:
            async with GNS3Client(s.gns3_url, s.gns3_user, s.gns3_password) as c:
                return await deploy_topology(c, spec, dry_run=dry_run, start=start, reuse_project=reuse)

        try:
            res = _run_async(_run_p1)
        except GNS3Error as exc:
            console.print(f"[red]Deploy failed:[/red] {exc}")
            raise typer.Exit(1) from exc
        console.print(res)
        return

    # Phase 2 declarative flow: render -> validate -> deploy -> (optional) Nornir push
    builder = ConfigBuilder()
    configs = builder.build_all(spec.nodes)
    vendor = str(spec.project.get("vendor") or s.device_type.removesuffix("_telnet").removesuffix("_ssh"))
    validator = ConfigValidator(vendor)
    validation_results = validator.validate_all(configs)

    errors: list[str] = []
    for name, vr in validation_results.items():
        if not vr.is_valid:
            errors.extend(f"{name}: {e}" for e in vr.errors)
        errors.extend(f"{name}: FORBIDDEN {fb}" for fb in builder.has_forbidden_lines(configs[name], vendor))
    if errors:
        console.print("[red]Config validation failed:[/red]")
        for e in errors:
            console.print(f"  * {e}")
        raise typer.Exit(1)

    console.print("\n[bold]TOPOLOGY DEPLOY PLAN[/bold]")
    console.print(f"Project : {spec.project.get('name', file.stem)}")
    console.print(f"Vendor  : {vendor}")
    console.print(f"Nodes   : {len(spec.nodes)}")
    console.print(f"Links   : {len(spec.links)}")
    console.print(f"Configs : {len(configs)} rendered")
    console.print(f"Dry-run : {dry_run}")
    console.print(f"Start   : {start}")

    classifier = get_classifier()
    approval_lines = 0
    for cfg in configs.values():
        for line in cfg.splitlines():
            line = line.strip()
            if not line or line.startswith("!"):
                continue
            if classifier.classify(line, vendor).requires_approval:
                approval_lines += 1

    if approval_lines:
        console.print(f"\n[yellow]Note: {approval_lines} config line(s) require approval before push[/yellow]")
    else:
        console.print("\n[green]OK: No approval-gated config lines detected[/green]")

    per_device_cmds = {name: builder.config_to_commands(cfg) for name, cfg in configs.items()}

    if dry_run:
        if push_configs and per_device_cmds:
            inv = inventory_from_topology(spec, s)
            dry_res = deploy_configs_task(inv, per_device_cmds, dry_run=True)
            console.print(f"Nornir dry-run: {len(dry_res)} host(s) validated")
        console.print("\n[blue]Dry-run complete. No changes made.[/blue]")
        return

    project_name = str(spec.project["name"])

    async def _run_p2() -> tuple[dict[str, Any], list[Any]]:
        async with GNS3Client(s.gns3_url, s.gns3_user, s.gns3_password) as c:
            deploy_res = await deploy_phase2_topology(
                c,
                project_name=project_name,
                nodes=spec.nodes,
                links=spec.links,
                start=start,
                reuse_project=reuse,
            )
            nodes_live = await c.list_nodes(deploy_res["project_id"]) if push_configs else []
            return deploy_res, nodes_live

    try:
        result, live_nodes = _run_async(_run_p2)
    except GNS3Error as exc:
        console.print(f"[red]Deploy failed:[/red] {exc}")
        raise typer.Exit(1) from exc

    console.print(f"\n[green]OK Project created:[/green] {result['project_id']}")
    console.print(f"  Nodes : {len(result['node_ids'])}")
    console.print(f"  Links : {len(spec.links)}")
    if start:
        console.print("  Status: All nodes started")

    if push_configs and per_device_cmds:
        if not start:
            console.print("[red]Cannot push configs: pass --start so GNS3 assigns console ports.[/red]")
            raise typer.Exit(1)
        if not sys.stdin.isatty():
            console.print("[red]Refusing:[/red] pushing configs requires an interactive terminal.")
            raise typer.Exit(2)
        answer = typer.prompt(
            f"\nType APPROVE to push rendered configs to {len(per_device_cmds)} device(s)",
            default="",
        )
        if answer.strip() != "APPROVE":
            console.print("Cancelled; GNS3 topology created without pushing configs.")
            return

        vars_map = {n.name: n.variables for n in spec.nodes}
        inv = inventory_from_gns3_nodes(live_nodes, s, node_variables=vars_map)
        nornir_res = deploy_configs_task(inv, per_device_cmds, dry_run=False)
        failed = 0
        for host, mr in nornir_res.items():
            if mr.failed:
                failed += 1
                console.print(f"  [red]FAIL {host}: {mr.exception}[/red]")
            else:
                console.print(f"  [green]OK   {host}: config pushed[/green]")
        if failed:
            raise typer.Exit(1)


@app.command()
def changes() -> None:
    """List change requests."""
    items = _manager().store.list()
    if not items:
        console.print("No change requests.")
    for c in items:
        console.print(f"{c.id}  {c.status.value:<17} {c.highest_risk:<11} {c.title}")


@app.command("show-change")
def show_change(change_id: str) -> None:
    """Show a change request in full."""
    from ..network.change import ChangeManager

    cr = _manager().store.load(change_id)
    console.print(ChangeManager.format_summary(cr), markup=False)


@app.command()
def approve(change_id: str) -> None:
    """Human approval of a change request (interactive terminal required)."""
    from ..network.change import ChangeManager

    if not sys.stdin.isatty():
        console.print("[red]Refusing:[/red] approval needs an interactive terminal (a human).")
        raise typer.Exit(2)
    mgr = _manager()
    cr = mgr.store.load(change_id)
    console.print(ChangeManager.format_summary(cr), markup=False)
    answer = typer.prompt(
        f"\nType APPROVE to approve {change_id} (anything else cancels)", default=""
    )
    if answer.strip() != "APPROVE":
        console.print("Cancelled; change stays PENDING_APPROVAL.")
        raise typer.Exit(1)
    mgr.approve_change(change_id, getpass.getuser())
    console.print(f"[green]{change_id} APPROVED.[/green] The agent may now call apply_change.")


@app.command()
def reject(change_id: str, reason: str = typer.Option("", help="Why")) -> None:
    """Reject a change request."""
    _manager().reject_change(change_id, reason or "rejected by user")
    console.print(f"{change_id} rejected.")


@app.command("apply-change")
def apply_change(
    change_id: str,
    dry_run: bool = typer.Option(False, "--dry-run", help="Validate without touching devices"),
) -> None:
    """Apply an approved change request (backup -> push -> verify -> auto-rollback)."""
    from ..network.change import ChangePolicyError, ChangeStateError

    mgr = _manager()

    async def _run() -> Any:
        return await mgr.execute_change(change_id, dry_run=dry_run)

    try:
        cr = _run_async(_run)
    except (ChangePolicyError, ChangeStateError, FileNotFoundError) as exc:
        console.print(f"[red]Cannot apply {change_id}:[/red] {exc}")
        raise typer.Exit(1) from exc

    console.print(f"Change {cr.id}: status={cr.status.value}")
    if cr.status.value in ("FAILED", "ROLLED_BACK"):
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
