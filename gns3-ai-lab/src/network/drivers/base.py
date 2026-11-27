"""
Base NetworkDriver - contract for every device driver.

Safety is enforced *in the driver*, not just in the callers:

* ``send_command`` (public) refuses everything the classifier does not rate SAFE.
* ``send_config_commands`` is meant to be called ONLY by ``ChangeManager`` after a human
  approved the change. It is deliberately not exposed by the MCP server.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..safety.classifier import SafetyLevel, get_classifier


class CommandBlockedError(PermissionError):
    """Raised when a command is not allowed through the read-only path."""


class NetworkDriver(ABC):
    """Abstract base class for network device drivers."""

    def __init__(
        self,
        host: str,
        username: str = "",
        password: str = "",
        port: int = 22,
        device_type: str = "generic",
        secret: str | None = None,
        name: str | None = None,
    ):
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self.device_type = device_type
        self.secret = secret
        self.name = name or host
        self._connection = None
        self._connected = False

    @property
    def vendor(self) -> str:
        """Vendor key used by the classifier (``cisco_ios_telnet`` -> ``cisco_ios``)."""
        return self.device_type.removesuffix("_telnet").removesuffix("_ssh")

    # -- public, safe API ------------------------------------------------

    async def send_command(self, command: str) -> str:
        """Run a READ-ONLY command. Anything not classified SAFE is refused."""
        result = get_classifier().classify(command, self.vendor)
        if result.level != SafetyLevel.SAFE:
            raise CommandBlockedError(
                f"Command {command!r} blocked on read-only path "
                f"[{result.level.value}]: {result.reason}. "
                "Use propose_change/apply_change for modifications."
            )
        return await self._send_command(command)

    async def get_running_config(self) -> str:
        return await self.send_command("show running-config")

    # -- driver-specific -------------------------------------------------

    @abstractmethod
    async def connect(self) -> None:
        """Establish connection to the device."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Close connection to the device."""

    @abstractmethod
    async def _send_command(self, command: str) -> str:
        """Raw command execution (no safety check). Do not call directly."""

    @abstractmethod
    async def send_config_commands(self, commands: list[str]) -> str:
        """Push configuration lines. ONLY ChangeManager may call this (after approval)."""

    @abstractmethod
    async def ping(self, target: str) -> bool:
        """Ping a target address, True if at least one reply."""

    @abstractmethod
    async def check_routing_protocols(self) -> dict[str, bool]:
        """Quick health check of major routing protocols."""

    async def __aenter__(self) -> NetworkDriver:
        await self.connect()
        return self

    async def __aexit__(self, *args) -> None:
        await self.disconnect()
