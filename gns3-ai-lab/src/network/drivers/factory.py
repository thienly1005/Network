"""Build a driver for a GNS3 node (telnet console) from settings."""

from __future__ import annotations

from ...config import Settings, get_settings
from ...gns3 import GNS3Client, GNS3Error, GNS3Node, GNS3NodeStatus
from .base import NetworkDriver
from .cisco_ios import CiscoIOSDriver


def driver_for_node(
    client: GNS3Client, node: GNS3Node, settings: Settings | None = None
) -> NetworkDriver:
    """Create a (not yet connected) driver that talks to the node's console."""
    settings = settings or get_settings()
    if node.status != GNS3NodeStatus.STARTED:
        raise GNS3Error(f"Node {node.name} is {node.status.value}; start it first.")
    host, port = client.console_endpoint(node, settings.console_host)
    return CiscoIOSDriver(
        host=host,
        port=port,
        username=settings.device_username,
        password=settings.device_password,
        secret=settings.device_secret or None,
        device_type=settings.device_type,
        name=node.name,
        timeout=settings.command_timeout,
    )
