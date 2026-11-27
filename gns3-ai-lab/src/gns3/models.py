"""
GNS3 Data Models - Pydantic models for GNS3 REST API responses.

Provides type-safe data structures for GNS3 entities:
- Projects, Nodes, Links, Computes, Templates
- Node status enumeration
"""

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GNS3NodeStatus(str, Enum):
    """Node status values from GNS3 API."""

    STARTED = "started"
    STOPPED = "stopped"
    SUSPENDED = "suspended"
    UNKNOWN = "unknown"


class GNS3Project(BaseModel):
    """GNS3 Project model."""

    model_config = ConfigDict(extra="allow")

    project_id: str = Field(alias="project_id")
    name: str
    status: str = "closed"
    path: str | None = None
    filename: str | None = None
    directory: str | None = None
    last_opened: str | None = None
    auto_close: bool | None = None


class GNS3Node(BaseModel):
    """GNS3 Node model - represents a network device in a project."""

    model_config = ConfigDict(extra="allow")

    node_id: str = Field(alias="node_id")
    project_id: str
    name: str
    status: GNS3NodeStatus = GNS3NodeStatus.UNKNOWN
    node_type: str = Field(default="qemu", alias="node_type")
    compute_id: str = Field(default="local", alias="compute_id")
    template_id: str | None = Field(default=None, alias="template_id")
    console: int | None = None
    console_host: str | None = None
    console_type: str | None = None
    port: int | None = None
    image: str | None = None
    ram: int | None = None
    vcpus: int | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    x: float | None = None
    y: float | None = None
    z: int | None = None


class GNS3Link(BaseModel):
    """GNS3 Link model - represents a connection between nodes."""

    model_config = ConfigDict(extra="allow")

    link_id: str = Field(alias="link_id")
    project_id: str
    nodes: list[dict[str, Any]] = Field(default_factory=list)
    link_type: str = Field(default="ethernet", alias="link_type")
    suspend: bool = False
    capturing: bool = False


class GNS3Compute(BaseModel):
    """GNS3 Compute model - represents a GNS3 VM/server."""

    model_config = ConfigDict(extra="allow")

    compute_id: str = Field(alias="compute_id")
    name: str
    status: str | None = None
    protocol: str | None = None
    host: str | None = None
    port: int | None = None
    connected: bool | None = None


class GNS3Template(BaseModel):
    """GNS3 Template model - device template definition."""

    model_config = ConfigDict(extra="allow")

    template_id: str = Field(alias="template_id")
    name: str
    template_type: str = Field(default="qemu", alias="template_type")
    compute_id: str | None = Field(default=None, alias="compute_id")
    category: str | None = None
    ram: int | None = None
    vcpus: int | None = None
