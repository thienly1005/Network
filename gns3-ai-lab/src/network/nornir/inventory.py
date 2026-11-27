"""Nornir inventory builder — creates Nornir Inventory from topology specs or live GNS3 nodes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from nornir.core.inventory import (
    ConnectionOptions,
    Defaults,
    Groups,
    Host,
    Hosts,
    Inventory,
)

from ...config import Settings, get_settings
from ...gns3.models import GNS3Node
from ...gns3.topology import Phase2TopologySpec, TopologySpec


def _connection_options(settings: Settings) -> dict[str, ConnectionOptions]:
    if not settings.device_secret:
        return {}
    return {"netmiko": ConnectionOptions(extras={"secret": settings.device_secret})}


def _resolve_console_host(raw_host: str | None, settings: Settings) -> str:
    host = settings.console_host or raw_host or settings.gns3_host
    if host in ("0.0.0.0", "::", ""):
        return settings.gns3_host
    return host


def inventory_from_topology(
    topology: Phase2TopologySpec | TopologySpec | Sequence[str],
    settings: Settings | None = None,
) -> Inventory:
    """Build a Nornir Inventory from a Phase 1/2 TopologySpec or a list of device names.

    When a Phase 2 spec includes ``variables.mgmt_ip``, that IP is used as the host;
    otherwise the GNS3 server/console host is used as a placeholder until GNS3 console
    ports are resolved via :func:`inventory_from_gns3_nodes`.
    """
    settings = settings or get_settings()
    hosts: dict[str, Host] = {}
    console_host = settings.console_host or settings.gns3_host
    conn_opts = _connection_options(settings)

    if isinstance(topology, Phase2TopologySpec):
        default_platform = settings.device_type
        for idx, node in enumerate(topology.nodes, 1):
            vars_dict = dict(node.variables)
            hostname = str(vars_dict.get("mgmt_ip") or console_host)
            raw_port = vars_dict.get("mgmt_port")
            port = int(raw_port) if raw_port is not None else (23 if "telnet" in default_platform else 22)
            hosts[node.name] = Host(
                name=node.name,
                hostname=hostname,
                port=port,
                username=settings.device_username,
                password=settings.device_password,
                platform=default_platform,
                data={
                    "device_name": node.name,
                    "node_index": idx,
                    "template": node.template,
                    "config_template": node.config_template,
                    "variables": vars_dict,
                },
                connection_options=conn_opts,
            )
    elif isinstance(topology, TopologySpec):
        default_port = 23 if "telnet" in settings.device_type else 22
        for idx, p1_node in enumerate(topology.nodes, 1):
            hosts[p1_node.name] = Host(
                name=p1_node.name,
                hostname=console_host,
                port=default_port,
                username=settings.device_username,
                password=settings.device_password,
                platform=settings.device_type,
                data={"device_name": p1_node.name, "node_index": idx, "template": p1_node.template},
                connection_options=conn_opts,
            )
    else:
        default_port = 23 if "telnet" in settings.device_type else 22
        for idx, name in enumerate(topology, 1):
            hosts[name] = Host(
                name=name,
                hostname=console_host,
                port=default_port,
                username=settings.device_username,
                password=settings.device_password,
                platform=settings.device_type,
                data={"device_name": name, "node_index": idx},
                connection_options=conn_opts,
            )

    return Inventory(hosts=Hosts(hosts), groups=Groups(), defaults=Defaults())


def inventory_from_gns3_nodes(
    nodes: Sequence[GNS3Node | Mapping[str, Any]],
    settings: Settings | None = None,
    node_variables: Mapping[str, Mapping[str, Any]] | None = None,
) -> Inventory:
    """Build a Nornir Inventory from live GNS3 nodes using their assigned telnet console ports."""
    settings = settings or get_settings()
    hosts: dict[str, Host] = {}
    conn_opts = _connection_options(settings)
    vars_map = node_variables or {}

    for node in nodes:
        if isinstance(node, GNS3Node):
            name = node.name
            console = node.console
            raw_host: str | None = node.console_host
            node_id: str | None = node.node_id
        else:
            name = str(node["name"])
            console = node.get("console")
            raw_val = node.get("console_host")
            raw_host = str(raw_val) if raw_val is not None else None
            nid_val = node.get("node_id")
            node_id = str(nid_val) if nid_val is not None else None

        if console is None:
            raise ValueError(f"Node {name!r} has no console port (is it started?)")

        port = int(console)
        hostname = _resolve_console_host(raw_host, settings)
        hosts[name] = Host(
            name=name,
            hostname=hostname,
            port=port,
            username=settings.device_username,
            password=settings.device_password,
            platform=settings.device_type,
            data={
                "device_name": name,
                "gns3_console_port": port,
                "node_id": node_id,
                "variables": dict(vars_map.get(name, {})),
            },
            connection_options=conn_opts,
        )

    return Inventory(hosts=Hosts(hosts), groups=Groups(), defaults=Defaults())
