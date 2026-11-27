import pytest

from src.network.drivers import CommandBlockedError, NetworkDriver


class FakeDriver(NetworkDriver):
    def __init__(self):
        super().__init__("h", device_type="cisco_ios_telnet")
        self.sent = []

    async def connect(self): ...
    async def disconnect(self): ...
    async def _send_command(self, command):
        self.sent.append(command)
        return "ok"

    async def send_config_commands(self, commands):
        return ""

    async def ping(self, target):
        return True

    async def check_routing_protocols(self):
        return {}


def test_vendor_strips_transport_suffix():
    assert FakeDriver().vendor == "cisco_ios"


async def test_send_command_allows_show():
    d = FakeDriver()
    assert await d.send_command("show version") == "ok"
    assert d.sent == ["show version"]


@pytest.mark.parametrize(
    "cmd", ["reload", "configure terminal", "hostname X", "show version; reload"]
)
async def test_send_command_blocks_non_safe(cmd):
    d = FakeDriver()
    with pytest.raises(CommandBlockedError):
        await d.send_command(cmd)
    assert d.sent == []
