"""
MCP server: lets an AI agent (Cline, GitHub Copilot agent mode, Claude, ...) operate a GNS3 lab.

Run (stdio transport):   python -m src.mcp_server        or   gns3-ai-lab-mcp

Safety model
------------
* Read tools (list/show/backup) are always allowed. ``device_show`` only accepts commands the
  classifier rates SAFE.
* There is NO tool that pushes arbitrary config. Modifications go through
  ``propose_change`` -> human runs ``gns3-ai-lab approve CR-xxx`` in a terminal ->
  ``apply_change``. The agent cannot approve its own change.
* In your MCP client keep ``apply_change`` / ``gns3_stop_node`` / ``gns3_deploy_topology`` OUT
  of auto-approve so you also get a confirmation click.
"""

from __future__ import annotations

import difflib
import functools
import inspect
import logging
import re
import sys
from pathlib import Path
from typing import Any

from ..config import get_settings
from ..gns3 import (
    GNS3Client,
    GNS3Error,
    GNS3NodeStatus,
    Phase2TopologySpec,
    TopologySpec,
    deploy_phase2_topology,
    deploy_topology,
    load_topology_spec,
)
from ..network.change import ChangeManager, ChangePolicyError, ChangeStateError, ChangeStore
from ..network.config.builder import ConfigBuilder
from ..network.config.validator import ConfigValidator
from ..network.drivers import CommandBlockedError
from ..network.drivers.factory import driver_for_node
from ..network.safety import get_classifier

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _Server  # type: ignore[import-not-found]
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore[attr-defined, no-redef]

logging.basicConfig(level=logging.INFO, stream=sys.stderr)  # stdout is the MCP channel
log = logging.getLogger("gns3-ai-lab")

INSTRUCTIONS = """\
You operate a GNS3 network LAB. Workflow:
1. Discover: gns3_list_projects -> gns3_list_nodes / gns3_list_links.
2. Understand before changing: device_show (read-only) e.g. 'show ip interface brief'.
3. To change anything: propose_change (per-device config lines, rollback lines, verify checks).
   Then STOP and ask the human to run:  gns3-ai-lab approve <CR-id>
4. Only after the human confirms approval call apply_change. Then report the verification result.
Never try to work around the safety layer. Config is pushed to running-config only (not saved).
"""

mcp = _Server("gns3-ai-lab", instructions=INSTRUCTIONS)


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------


def _client() -> GNS3Client:
    s = get_settings()
    return GNS3Client(s.gns3_url, s.gns3_user, s.gns3_password)


def _manager() -> ChangeManager:
    s = get_settings()
    return ChangeManager(
        store=ChangeStore(s.changes_dir),
        driver_provider=_driver_provider,
        backups_dir=s.backups_dir,
        audit_log=s.audit_log,
    )


async def _driver_provider(cr: Any, device: str):
    async with _client() as client:
        node = await client.get_node_by_name(cr.project_id, device)
        if node is None:
            raise GNS3Error(f"Node {device!r} not found in project {cr.project_id}")
        return driver_for_node(client, node)


def _tool(fn):
    """Register as MCP tool and turn expected errors into readable {'error': ...} results."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except (
            GNS3Error,
            CommandBlockedError,
            ChangePolicyError,
            ChangeStateError,
            KeyError,
            ValueError,
        ) as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}
        except Exception as exc:  # noqa: BLE001 - netmiko/network failures
            log.exception("tool %s failed", fn.__name__)
            return {"error": f"{type(exc).__name__}: {exc}"}

    # Tools may return {"error": ...} instead of their normal payload, so do not let the
    # SDK derive a strict output schema (e.g. list[...]) from the original annotation.
    wrapper.__signature__ = inspect.signature(fn).replace(return_annotation=Any)  # type: ignore[attr-defined]
    return mcp.tool()(wrapper)


async def _node_driver(client: GNS3Client, project_id: str, node_name: str):
    node = await client.get_node_by_name(project_id, node_name)
    if node is None:
        raise GNS3Error(f"Node {node_name!r} not found in project {project_id}")
    return driver_for_node(client, node)


# ----------------------------------------------------------------------
# GNS3 topology tools
# ----------------------------------------------------------------------


@_tool
async def gns3_status() -> dict[str, Any]:
    """Check that the GNS3 server is reachable; returns its version and project count."""
    async with _client() as c:
        return {"version": await c.get_version(), "projects": len(await c.list_projects())}


@_tool
async def gns3_list_projects() -> list[dict[str, Any]]:
    """List GNS3 projects (id, name, status)."""
    async with _client() as c:
        return [
            {"project_id": p.project_id, "name": p.name, "status": p.status}
            for p in await c.list_projects()
        ]


@_tool
async def gns3_open_project(project_id: str) -> dict[str, Any]:
    """Open a project so its nodes can be listed/started."""
    async with _client() as c:
        p = await c.open_project(project_id)
        return {"project_id": p.project_id, "name": p.name, "status": p.status}


@_tool
async def gns3_list_nodes(project_id: str) -> list[dict[str, Any]]:
    """List nodes of a project with status and console port."""
    async with _client() as c:
        return [
            {
                "name": n.name,
                "status": n.status.value,
                "type": n.node_type,
                "console": n.console,
                "console_type": n.console_type,
                "node_id": n.node_id,
            }
            for n in await c.list_nodes(project_id)
        ]


@_tool
async def gns3_list_links(project_id: str) -> list[str]:
    """List links as 'R1 Gi0/0 <-> R2 Gi0/0' strings (adapter/port shown by GNS3 labels)."""
    async with _client() as c:
        names = {n.node_id: n.name for n in await c.list_nodes(project_id)}
        out = []
        for link in await c.list_links(project_id):
            ends = []
            for e in link.nodes:
                label = (e.get("label") or {}).get(
                    "text"
                ) or f"{e.get('adapter_number')}/{e.get('port_number')}"
                ends.append(f"{names.get(str(e.get('node_id') or ''), '?')} {label}")
            out.append(" <-> ".join(ends))
        return out


@_tool
async def gns3_list_templates() -> list[dict[str, str]]:
    """List device templates available for topology deployment."""
    async with _client() as c:
        return [
            {"name": t.name, "type": t.template_type, "category": t.category or ""}
            for t in await c.list_templates()
        ]


@_tool
async def gns3_start_node(project_id: str, node_name: str) -> dict[str, Any]:
    """Start a node and wait until it reports 'started' (console port becomes available)."""
    async with _client() as c:
        node = await c.get_node_by_name(project_id, node_name)
        if node is None:
            raise GNS3Error(f"Node {node_name!r} not found")
        await c.start_node(project_id, node.node_id)
        node = await c.wait_for_node_status(
            project_id, node.node_id, GNS3NodeStatus.STARTED, timeout=60, interval=2
        )
        return {
            "name": node.name,
            "status": node.status.value,
            "console": node.console,
            "note": "IOS images need 1-3 min to boot before the CLI responds.",
        }


@_tool
async def gns3_stop_node(project_id: str, node_name: str, confirm: bool = False) -> dict[str, Any]:
    """Stop a node. Unsaved running-config is LOST, so confirm=True is required."""
    if not confirm:
        return {
            "error": "Stopping loses unsaved running-config. Ask the human, then call with confirm=True."
        }
    async with _client() as c:
        node = await c.get_node_by_name(project_id, node_name)
        if node is None:
            raise GNS3Error(f"Node {node_name!r} not found")
        await c.stop_node(project_id, node.node_id)
        return {"name": node.name, "status": "stopping"}


@_tool
async def gns3_deploy_topology(
    topology_yaml: str, dry_run: bool = True, start: bool = False
) -> dict[str, Any]:
    """Create a project from a YAML topology (name, nodes[{name,template,x,y}], links[["R1:0/0","R2:0/0"]]).

    Defaults to dry_run=True: validates templates and returns the plan. Re-call with
    dry_run=False (after the human agrees) to actually create it.
    """
    import yaml

    spec = TopologySpec(**(yaml.safe_load(topology_yaml) or {}))
    async with _client() as c:
        return await deploy_topology(c, spec, dry_run=dry_run, start=start)


@_tool
async def gns3_deploy_topology_file(
    topology_path: str,
    dry_run: bool = True,
    start: bool = False,
    reuse_project: bool = False,
) -> dict[str, Any]:
    """Deploy a Phase 1 or Phase 2 declarative topology YAML file to GNS3.

    For Phase 2 topologies, renders Jinja2 configs, runs syntax + safety validation, and
    returns the deployment plan (dry_run=True by default). Does not push device configs;
    use propose_change -> human approve -> apply_change for device configurations.
    """
    path = Path(topology_path)
    if not path.is_file():
        raise ValueError(f"Topology file not found: {topology_path}")
    spec = load_topology_spec(path)
    if not isinstance(spec, Phase2TopologySpec):
        async with _client() as c:
            return await deploy_topology(
                c, spec, dry_run=dry_run, start=start, reuse_project=reuse_project
            )

    builder = ConfigBuilder()
    configs = builder.build_all(spec.nodes)
    vendor = str(spec.project.get("vendor", "cisco_ios"))
    validator = ConfigValidator(vendor)
    for node_name, cfg in configs.items():
        vr = validator.validate(cfg)
        if not vr.is_valid:
            raise ValueError(f"Config validation failed for {node_name}: {'; '.join(vr.errors)}")
        forbidden = builder.has_forbidden_lines(cfg, vendor)
        if forbidden:
            raise ChangePolicyError(f"{node_name}: forbidden command(s): {'; '.join(forbidden)}")

    async with _client() as c:
        res = await deploy_phase2_topology(
            c,
            project_name=str(spec.project["name"]),
            nodes=spec.nodes,
            links=spec.links,
            dry_run=dry_run,
            start=start,
            reuse_project=reuse_project,
        )
    res["rendered_configs"] = sorted(configs)
    return res


# ----------------------------------------------------------------------
# Device tools (read-only)
# ----------------------------------------------------------------------


@_tool
async def device_show(project_id: str, node_name: str, command: str) -> dict[str, Any]:
    """Run a READ-ONLY CLI command (show/ping/traceroute...) on a started node.

    Anything the safety classifier does not rate SAFE is refused.
    """
    async with _client() as c:
        drv = await _node_driver(c, project_id, node_name)
        async with drv:
            output = await drv.send_command(command)
    return {"node": node_name, "command": command, "output": output}


@_tool
async def device_config_diff(
    project_id: str, node_name: str, topology_path: str
) -> dict[str, Any]:
    """Diff a running node's live running-config against its intended config from topology YAML."""
    path = Path(topology_path)
    if not path.is_file():
        raise ValueError(f"Topology file not found: {topology_path}")
    spec = load_topology_spec(path)
    if not isinstance(spec, Phase2TopologySpec):
        raise ValueError("device_config_diff requires a Phase 2 topology YAML with templates")
    node_spec = next((n for n in spec.nodes if n.name == node_name), None)
    if node_spec is None:
        raise ValueError(f"Node {node_name!r} not found in {topology_path}")
    intended = ConfigBuilder().build_node_config(node_spec)

    async with _client() as c:
        drv = await _node_driver(c, project_id, node_name)
        async with drv:
            live = await drv.get_running_config()

    diff_lines = list(
        difflib.unified_diff(
            live.splitlines(),
            intended.splitlines(),
            fromfile=f"{node_name}:running-config",
            tofile=f"{node_name}:intended-config",
            lineterm="",
        )
    )
    return {
        "node": node_name,
        "has_diff": bool(diff_lines),
        "diff": "\n".join(diff_lines) if diff_lines else "(no differences)",
    }


@_tool
async def device_backup_config(project_id: str, node_name: str) -> dict[str, Any]:
    """Save the node's running-config to the local backups folder; returns the file path."""
    async with _client() as c:
        drv = await _node_driver(c, project_id, node_name)
        async with drv:
            cfg = await drv.get_running_config()
    from datetime import datetime

    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", node_name)
    path = get_settings().backups_dir / "manual" / f"{safe}.{datetime.now():%Y%m%d-%H%M%S}.cfg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(cfg, encoding="utf-8")
    return {"node": node_name, "path": str(path), "lines": len(cfg.splitlines())}


@_tool
async def classify_command(command: str, vendor: str = "cisco_ios") -> dict[str, Any]:
    """Explain how the safety layer rates a command (SAFE/CAUTION/DANGEROUS/DESTRUCTIVE/FORBIDDEN)."""
    r = get_classifier().classify(command, vendor)
    return {
        "command": command,
        "level": r.level.value,
        "reason": r.reason,
        "requires_approval": r.requires_approval,
        "rollback_hint": r.rollback_hint,
        "impact_radius": r.impact_radius,
    }


# ----------------------------------------------------------------------
# Change workflow
# ----------------------------------------------------------------------


@_tool
async def propose_change(
    title: str,
    project_id: str,
    device_commands: dict[str, list[str]],
    description: str = "",
    rollback_commands: dict[str, list[str]] | None = None,
    verify: list[dict[str, str]] | None = None,
    vendor: str = "cisco_ios",
) -> dict[str, Any]:
    """Propose a configuration change. Nothing is applied yet.

    device_commands: {"R1": ["interface g0/0", "ip address 10.0.0.1 255.255.255.0", "no shutdown"]}
      (config-mode lines WITHOUT 'configure terminal' / 'end' / 'write memory')
    rollback_commands: same shape, executed automatically if the change fails.
    verify: [{"device": "R1", "command": "show ip ospf neighbor", "expect": "FULL"}]

    Afterwards tell the human to run:  gns3-ai-lab approve <change_id>
    """
    cr = _manager().create_change(
        title,
        description,
        device_commands,
        project_id=project_id,
        vendor=vendor,
        rollback_commands=rollback_commands,
        verify=verify,
    )
    return {
        "change_id": cr.id,
        "status": cr.status.value,
        "risk": cr.highest_risk,
        "summary": ChangeManager.format_summary(cr),
        "next_step": f"Ask the human to review and run: gns3-ai-lab approve {cr.id}  "
        "then call apply_change.",
    }


@_tool
async def get_change(change_id: str) -> dict[str, Any]:
    """Show a change request (status, classification, audit trail, validation results)."""
    cr = _manager().store.load(change_id)
    return {**cr.to_dict(), "summary": ChangeManager.format_summary(cr)}


@_tool
async def list_changes() -> list[dict[str, str]]:
    """List all change requests with their status."""
    return [
        {"id": c.id, "title": c.title, "status": c.status.value, "risk": c.highest_risk}
        for c in _manager().store.list()
    ]


@_tool
async def apply_change(change_id: str, dry_run: bool = False) -> dict[str, Any]:
    """Apply a change that a HUMAN already approved. Backs up, pushes, verifies, rolls back on failure."""
    cr = await _manager().execute_change(change_id, dry_run=dry_run)
    return {
        "change_id": cr.id,
        "status": cr.status.value,
        "dry_run": dry_run,
        "validation": cr.validation_results,
        "backups": cr.backups,
        "audit": cr.audit_log[-8:],
    }


def main() -> None:
    Path(get_settings().state_dir).mkdir(parents=True, exist_ok=True)
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
