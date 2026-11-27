"""
GNS3 REST API Client - typed async client for GNS3 Server API v2.

Covers: projects, nodes (lifecycle + templates), links, computes, templates.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from .models import (
    GNS3Compute,
    GNS3Link,
    GNS3Node,
    GNS3NodeStatus,
    GNS3Project,
    GNS3Template,
)

logger = logging.getLogger(__name__)


class GNS3Error(Exception):
    """Base exception for GNS3 client errors."""


class GNS3NotFoundError(GNS3Error):
    """Raised when a GNS3 resource is not found."""


class GNS3ConnectionError(GNS3Error):
    """Raised when the GNS3 server cannot be reached."""


class GNS3Client:
    """
    Typed async client for the GNS3 Server REST API v2.

    Example:
        async with GNS3Client("http://127.0.0.1:3080") as client:
            for p in await client.list_projects():
                print(p.name, p.status)
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:3080",
        username: str | None = None,
        password: str | None = None,
        timeout: float = 30.0,
        verify_ssl: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self._transport = transport  # injectable for tests
        self._client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def host(self) -> str:
        """Hostname of the GNS3 server (used to reach telnet consoles)."""
        return urlparse(self.base_url).hostname or "127.0.0.1"

    async def connect(self) -> None:
        """Initialize the HTTP client without a context manager."""
        auth = (self.username, self.password) if self.username and self.password else None
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            auth=auth,
            timeout=self.timeout,
            verify=self.verify_ssl,
            transport=self._transport,
        )

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> GNS3Client:
        await self.connect()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("GNS3Client not initialized. Use 'async with' or call connect().")
        return self._client

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """Make an HTTP request and return parsed JSON (None for empty bodies)."""
        logger.debug("%s %s", method, path)
        try:
            resp = await self.client.request(method, path, params=params, json=json)
        except httpx.ConnectError as exc:
            raise GNS3ConnectionError(
                f"Cannot reach GNS3 server at {self.base_url}. Is GNS3 running? "
                "(check Edit > Preferences > Server)"
            ) from exc
        except httpx.TimeoutException as exc:
            raise GNS3ConnectionError(f"Timeout calling GNS3 server: {method} {path}") from exc

        if resp.status_code == 404:
            raise GNS3NotFoundError(f"Resource not found: {method} {path}")
        if resp.status_code >= 400:
            raise GNS3Error(f"GNS3 API error {resp.status_code} on {method} {path}: {resp.text}")
        if resp.status_code in (204, 205) or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return resp.text

    # ------------------------------------------------------------------
    # Server
    # ------------------------------------------------------------------

    async def get_version(self) -> dict[str, Any]:
        """Return GNS3 server version info."""
        return await self._request("GET", "/v2/version")

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    async def list_projects(self) -> list[GNS3Project]:
        data = await self._request("GET", "/v2/projects")
        return [GNS3Project(**item) for item in data]

    async def get_project(self, project_id: str) -> GNS3Project:
        return GNS3Project(**await self._request("GET", f"/v2/projects/{project_id}"))

    async def get_project_by_name(self, name: str) -> GNS3Project | None:
        for p in await self.list_projects():
            if p.name.lower() == name.lower():
                return p
        return None

    async def create_project(self, name: str, path: str | None = None) -> GNS3Project:
        payload: dict[str, Any] = {"name": name}
        if path:
            payload["path"] = path
        return GNS3Project(**await self._request("POST", "/v2/projects", json=payload))

    async def open_project(self, project_id: str) -> GNS3Project:
        return GNS3Project(**await self._request("POST", f"/v2/projects/{project_id}/open"))

    async def close_project(self, project_id: str) -> None:
        await self._request("POST", f"/v2/projects/{project_id}/close")

    async def delete_project(self, project_id: str) -> None:
        await self._request("DELETE", f"/v2/projects/{project_id}")

    # ------------------------------------------------------------------
    # Nodes
    # ------------------------------------------------------------------

    async def list_nodes(self, project_id: str) -> list[GNS3Node]:
        data = await self._request("GET", f"/v2/projects/{project_id}/nodes")
        return [GNS3Node(**item) for item in data]

    async def get_node(self, project_id: str, node_id: str) -> GNS3Node:
        data = await self._request("GET", f"/v2/projects/{project_id}/nodes/{node_id}")
        return GNS3Node(**data)

    async def get_node_by_name(self, project_id: str, name: str) -> GNS3Node | None:
        """Find a node by name (case-insensitive)."""
        for node in await self.list_nodes(project_id):
            if node.name.lower() == name.lower():
                return node
        return None

    async def create_node(
        self,
        project_id: str,
        name: str,
        node_type: str = "qemu",
        compute_id: str = "local",
        template_id: str | None = None,
        **properties: Any,
    ) -> GNS3Node:
        """Create a raw node (prefer create_node_from_template for appliances)."""
        payload: dict[str, Any] = {
            "name": name,
            "node_type": node_type,
            "compute_id": compute_id,
            "properties": properties,
        }
        if template_id:
            payload["template_id"] = template_id
        data = await self._request("POST", f"/v2/projects/{project_id}/nodes", json=payload)
        return GNS3Node(**data)

    async def create_node_from_template(
        self,
        project_id: str,
        template_id: str,
        x: int = 0,
        y: int = 0,
        compute_id: str = "local",
        name: str | None = None,
    ) -> GNS3Node:
        """Instantiate a node from a template (the normal way to add a device)."""
        payload: dict[str, Any] = {"x": x, "y": y, "compute_id": compute_id}
        data = await self._request(
            "POST", f"/v2/projects/{project_id}/templates/{template_id}", json=payload
        )
        node = GNS3Node(**data)
        if name and name != node.name:
            data = await self._request(
                "PUT", f"/v2/projects/{project_id}/nodes/{node.node_id}", json={"name": name}
            )
            node = GNS3Node(**data)
        return node

    async def delete_node(self, project_id: str, node_id: str) -> None:
        await self._request("DELETE", f"/v2/projects/{project_id}/nodes/{node_id}")

    async def start_node(self, project_id: str, node_id: str) -> None:
        await self._request("POST", f"/v2/projects/{project_id}/nodes/{node_id}/start")

    async def stop_node(self, project_id: str, node_id: str) -> None:
        await self._request("POST", f"/v2/projects/{project_id}/nodes/{node_id}/stop")

    async def suspend_node(self, project_id: str, node_id: str) -> None:
        await self._request("POST", f"/v2/projects/{project_id}/nodes/{node_id}/suspend")

    async def start_all_nodes(self, project_id: str) -> None:
        await self._request("POST", f"/v2/projects/{project_id}/nodes/start")

    async def stop_all_nodes(self, project_id: str) -> None:
        await self._request("POST", f"/v2/projects/{project_id}/nodes/stop")

    def console_endpoint(self, node: GNS3Node, override_host: str = "") -> tuple[str, int]:
        """Return (host, port) of the node's telnet console.

        GNS3 reports 0.0.0.0 when the console listens on all interfaces; in that case the
        host of the GNS3 server URL is used.
        """
        if node.console is None:
            raise GNS3Error(f"Node {node.name} has no console port (is it started?)")
        host = override_host or node.console_host or self.host
        if host in ("0.0.0.0", "::", ""):
            host = self.host
        return host, int(node.console)

    async def wait_for_node_status(
        self,
        project_id: str,
        node_id: str,
        target_status: GNS3NodeStatus,
        timeout: float = 120.0,
        interval: float = 5.0,
    ) -> GNS3Node:
        """Wait until a node reaches the target status."""
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            node = await self.get_node(project_id, node_id)
            if node.status == target_status:
                return node
            await asyncio.sleep(interval)
        raise TimeoutError(f"Node {node_id} did not reach {target_status.value} within {timeout}s")

    # ------------------------------------------------------------------
    # Links
    # ------------------------------------------------------------------

    async def list_links(self, project_id: str) -> list[GNS3Link]:
        data = await self._request("GET", f"/v2/projects/{project_id}/links")
        return [GNS3Link(**item) for item in data]

    async def create_link(
        self, project_id: str, nodes: list[dict[str, Any]], link_type: str = "ethernet"
    ) -> GNS3Link:
        """Create a link. ``nodes`` = [{"node_id", "adapter_number", "port_number"}, x2]."""
        payload = {"nodes": nodes, "link_type": link_type}
        data = await self._request("POST", f"/v2/projects/{project_id}/links", json=payload)
        return GNS3Link(**data)

    async def delete_link(self, project_id: str, link_id: str) -> None:
        await self._request("DELETE", f"/v2/projects/{project_id}/links/{link_id}")

    # ------------------------------------------------------------------
    # Computes & templates
    # ------------------------------------------------------------------

    async def list_computes(self) -> list[GNS3Compute]:
        data = await self._request("GET", "/v2/computes")
        return [GNS3Compute(**item) for item in data]

    async def get_compute(self, compute_id: str) -> GNS3Compute:
        return GNS3Compute(**await self._request("GET", f"/v2/computes/{compute_id}"))

    async def list_templates(self) -> list[GNS3Template]:
        data = await self._request("GET", "/v2/templates")
        return [GNS3Template(**item) for item in data]

    async def get_template_by_name(self, name: str) -> GNS3Template | None:
        for t in await self.list_templates():
            if t.name.lower() == name.lower():
                return t
        return None
