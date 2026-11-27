"""
Cisco IOS/IOS-XE driver - Netmiko wrapper.

Works over SSH (``device_type="cisco_ios"``) or the telnet consoles that GNS3 exposes
(``device_type="cisco_ios_telnet"``, the default for lab nodes).
The same class also serves other Netmiko platforms (``cisco_nxos``, ``arista_eos``,
``vyos`` ...) by passing another ``device_type``; only the protocol health checks are
IOS-specific.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from .base import NetworkDriver


class CiscoIOSDriver(NetworkDriver):
    """Driver for Cisco IOS/IOS-XE style CLIs using Netmiko."""

    def __init__(
        self,
        host: str,
        username: str = "",
        password: str = "",
        port: int = 22,
        secret: str | None = None,
        device_type: str = "cisco_ios",
        name: str | None = None,
        timeout: float = 30.0,
    ):
        super().__init__(
            host=host,
            username=username,
            password=password,
            port=port,
            device_type=device_type,
            secret=secret,
            name=name,
        )
        self.timeout = timeout
        # Netmiko sessions are not thread-safe: serialize access.
        self._lock = asyncio.Lock()

    async def _run(self, fn, *args: Any, **kwargs: Any) -> Any:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: fn(*args, **kwargs))

    async def connect(self) -> None:
        if self._connected:
            return
        from netmiko import ConnectHandler  # lazy: keeps import light for tests

        device = {
            "device_type": self.device_type,
            "host": self.host,
            "username": self.username,
            "password": self.password,
            "port": self.port,
            "secret": self.secret or "",
            "timeout": self.timeout,
            "conn_timeout": self.timeout,
            "fast_cli": False,
        }
        self._connection = await self._run(ConnectHandler, **device)
        if self.secret and self._connection is not None:
            await self._run(self._connection.enable)
        self._connected = True

    async def disconnect(self) -> None:
        if self._connection and self._connected:
            try:
                await self._run(self._connection.disconnect)
            finally:
                self._connected = False
                self._connection = None

    async def _send_command(self, command: str) -> str:
        async with self._lock:
            await self.connect()
            conn = self._connection
            if conn is None:
                raise RuntimeError("Driver failed to initialize connection")
            return await self._run(
                conn.send_command, command, read_timeout=self.timeout
            )

    async def send_config_commands(self, commands: list[str]) -> str:
        async with self._lock:
            await self.connect()
            conn = self._connection
            if conn is None:
                raise RuntimeError("Driver failed to initialize connection")
            return await self._run(conn.send_config_set, commands)

    async def ping(self, target: str) -> bool:
        output = await self.send_command(f"ping {target}")
        m = re.search(r"success rate is (\d+) percent", output, re.IGNORECASE)
        return bool(m and int(m.group(1)) > 0)

    async def check_routing_protocols(self) -> dict[str, bool]:
        result: dict[str, bool] = {}
        ospf = await self.send_command("show ip ospf neighbor")
        result["ospf"] = bool(re.search(r"\bFULL\b", ospf))
        bgp = await self.send_command("show ip bgp summary")
        # Established neighbours end the row with a prefix count (a number).
        rows = [ln for ln in bgp.splitlines() if re.match(r"^\s*\d+\.\d+\.\d+\.\d+\s", ln)]
        result["bgp"] = bool(rows) and all(re.search(r"\s\d+\s*$", r) for r in rows)
        return result
