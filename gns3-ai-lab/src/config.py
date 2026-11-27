"""Central settings, loaded from environment variables / a local ``.env`` file.

Never put secrets in code: copy ``.env.example`` to ``.env`` (git-ignored).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve .env relative to project root (parent of src/)
PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_prefix="GNS3AI_",
        extra="ignore",
        env_file_encoding="utf-8",
    )

    # GNS3 server (REST API v2)
    gns3_url: str = "http://127.0.0.1:3080"
    gns3_user: str | None = None
    gns3_password: str | None = None
    # Host used for telnet consoles. Empty = use the console_host reported by GNS3
    # (0.0.0.0 is mapped to the host of gns3_url).
    console_host: str = ""

    # Device login (GNS3 consoles usually have none -> leave empty)
    device_username: str = ""
    device_password: str = ""
    device_secret: str = ""
    # Netmiko device type. GNS3 consoles are telnet -> "cisco_ios_telnet".
    device_type: str = "cisco_ios_telnet"
    command_timeout: float = 30.0

    # Local state: change requests, audit log, config backups
    state_dir: Path = Field(default=Path(".gns3ai"))

    @property
    def gns3_host(self) -> str:
        return urlparse(self.gns3_url).hostname or "127.0.0.1"

    @property
    def changes_dir(self) -> Path:
        return self.state_dir / "changes"

    @property
    def backups_dir(self) -> Path:
        return self.state_dir / "backups"

    @property
    def audit_log(self) -> Path:
        return self.state_dir / "audit.jsonl"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings() -> None:
    get_settings.cache_clear()
