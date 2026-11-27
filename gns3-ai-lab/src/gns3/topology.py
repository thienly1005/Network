"""Declarative topology: describe a lab in YAML, deploy it through the GNS3 API.

Example ``topology.yaml``::

    name: ospf-demo
    nodes:
      - {name: R1, template: "Cisco IOSv", x: -150, y: 0}
      - {name: R2, template: "Cisco IOSv", x: 150, y: 0}
    links:
      - ["R1:0/0", "R2:0/0"]          # "node:adapter/port"
      - [{node: R1, adapter: 0, port: 1}, {node: SW1, adapter: 0, port: 0}]

An AI agent only has to write this small file; deployment is deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from .client import GNS3Client, GNS3Error

_END_RE = re.compile(r"^(?P<node>[^:]+):(?P<adapter>[^/]+)/(?P<port>.+)$")


def _to_int(value: str) -> int:
    """Convert adapter/port string to int.

    Handles both numeric ("0", "1") and named ("GigabitEthernet0") formats.
    Named interfaces extract the trailing number.
    """
    try:
        return int(value)
    except ValueError:
        m = re.search(r"(\d+)$", value)
        return int(m.group(1)) if m else 0


class LinkEnd(BaseModel):
    node: str
    adapter: int = 0
    port: int = 0

    @classmethod
    def parse(cls, raw: Any) -> LinkEnd:
        if isinstance(raw, LinkEnd):
            return raw
        if isinstance(raw, str):
            m = _END_RE.match(raw.strip())
            if not m:
                raise ValueError(f"Invalid link end {raw!r}; expected 'node:adapter/port'")
            return cls(node=m["node"], adapter=int(m["adapter"]), port=int(m["port"]))
        if isinstance(raw, dict):
            return cls(**raw)
        raise ValueError(f"Invalid link end: {raw!r}")


class NodeSpec(BaseModel):
    name: str
    template: str
    x: int = 0
    y: int = 0
    compute_id: str = "local"


class TopologySpec(BaseModel):
    name: str
    nodes: list[NodeSpec]
    links: list[tuple[LinkEnd, LinkEnd]] = Field(default_factory=list)

    @field_validator("links", mode="before")
    @classmethod
    def _parse_links(cls, v: Any) -> Any:
        out = []
        for pair in v or []:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"A link needs exactly 2 ends, got {pair!r}")
            out.append((LinkEnd.parse(pair[0]), LinkEnd.parse(pair[1])))
        return out

    @model_validator(mode="after")
    def _check_refs(self) -> TopologySpec:
        names = [n.name for n in self.nodes]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            raise ValueError(f"Duplicate node names: {sorted(dup)}")
        known = set(names)
        for a, b in self.links:
            for end in (a, b):
                if end.node not in known:
                    raise ValueError(f"Link references unknown node {end.node!r}")
        return self

    @classmethod
    def from_yaml(cls, path: str | Path) -> TopologySpec:
        with open(path, encoding="utf-8") as f:
            return cls(**(yaml.safe_load(f) or {}))


async def deploy_topology(
    client: GNS3Client,
    spec: TopologySpec,
    *,
    dry_run: bool = False,
    start: bool = False,
    reuse_project: bool = False,
) -> dict[str, Any]:
    """Create the project, nodes and links described by ``spec``.

    With ``dry_run`` nothing is created: templates are resolved and the plan returned.
    """
    templates = {t.name.lower(): t for t in await client.list_templates()}
    missing = sorted({n.template for n in spec.nodes if n.template.lower() not in templates})
    if missing:
        raise GNS3Error(
            f"Templates not found in GNS3: {missing}. Available: "
            f"{sorted(t.name for t in templates.values())}"
        )

    existing = await client.get_project_by_name(spec.name)
    if existing and not reuse_project:
        raise GNS3Error(
            f"Project {spec.name!r} already exists ({existing.project_id}). "
            "Choose another name or pass reuse_project=True."
        )

    plan = {
        "project": spec.name,
        "nodes": [f"{n.name} <- {n.template}" for n in spec.nodes],
        "links": [
            f"{a.node}:{a.adapter}/{a.port} <-> {b.node}:{b.adapter}/{b.port}"
            for a, b in spec.links
        ],
    }
    if dry_run:
        return {"dry_run": True, **plan}

    project = existing or await client.create_project(spec.name)
    if project.status != "opened":
        project = await client.open_project(project.project_id)

    ids: dict[str, str] = {}
    for n in spec.nodes:
        node = await client.create_node_from_template(
            project.project_id,
            templates[n.template.lower()].template_id,
            x=n.x,
            y=n.y,
            compute_id=n.compute_id,
            name=n.name,
        )
        ids[n.name] = node.node_id

    for a, b in spec.links:
        await client.create_link(
            project.project_id,
            [
                {"node_id": ids[a.node], "adapter_number": a.adapter, "port_number": a.port},
                {"node_id": ids[b.node], "adapter_number": b.adapter, "port_number": b.port},
            ],
        )

    if start:
        await client.start_all_nodes(project.project_id)

    return {"dry_run": False, "project_id": project.project_id, "node_ids": ids, **plan}


# ----------------------------------------------------------------------
# Phase 2: Declarative Topology Deployment
# ----------------------------------------------------------------------


class Phase2NodeSpec(BaseModel):
    """Phase 2 node specification from declarative topology YAML."""

    name: str
    template: str
    compute_id: str = "local"
    position: dict[str, int] = Field(default_factory=lambda: {"x": 0, "y": 0})
    config_template: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)


class Phase2TopologySpec(BaseModel):
    """Phase 2 full topology specification."""

    project: dict[str, Any]
    settings: dict[str, Any] = Field(default_factory=dict)
    nodes: list[Phase2NodeSpec]
    links: list[list[str]] = Field(default_factory=list)
    policies: list[str] = Field(default_factory=list)
    tests: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_refs(self) -> Phase2TopologySpec:
        names = [n.name for n in self.nodes]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            raise ValueError(f"Duplicate node names: {sorted(dup)}")
        known = set(names)
        for a, b in parse_phase2_links(self.links):
            for end in (a, b):
                if end.node not in known:
                    raise ValueError(f"Link references unknown node {end.node!r}")
        return self

    @classmethod
    def from_yaml(cls, path: str | Path) -> Phase2TopologySpec:
        with open(path, encoding="utf-8") as f:
            return cls(**(yaml.safe_load(f) or {}))


def load_topology_spec(path: str | Path) -> TopologySpec | Phase2TopologySpec:
    """Load either a Phase 1 (`TopologySpec`) or Phase 2 (`Phase2TopologySpec`) YAML file."""
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    if isinstance(raw, dict) and "project" in raw:
        return Phase2TopologySpec(**raw)
    return TopologySpec(**raw)


class Phase2LinkEnd(BaseModel):
    """Parse 'node:adapter/port' string into components.

    adapter/port can be numeric (0/0) or named (GigabitEthernet0/0).
    """

    node: str
    adapter: str = "0"
    port: str = "0"

    @classmethod
    def parse(cls, raw: str) -> Phase2LinkEnd:
        m = _END_RE.match(raw.strip())
        if not m:
            raise ValueError(f"Invalid link end {raw!r}; expected 'node:adapter/port'")
        return cls(node=m["node"], adapter=m["adapter"], port=m["port"])


def parse_phase2_links(raw_links: Sequence[Sequence[str]]) -> list[tuple[Phase2LinkEnd, Phase2LinkEnd]]:
    """Parse Phase 2 link format [['A:0/0', 'B:0/0'], ...]."""
    out = []
    for pair in raw_links:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"A link needs exactly 2 ends, got {pair!r}")
        out.append((Phase2LinkEnd.parse(pair[0]), Phase2LinkEnd.parse(pair[1])))
    return out


async def deploy_phase2_topology(
    client: GNS3Client,
    project_name: str,
    nodes: Sequence[Phase2NodeSpec],
    links: Sequence[Sequence[str]],
    *,
    dry_run: bool = False,
    start: bool = False,
    reuse_project: bool = False,
) -> dict[str, Any]:
    """
    Deploy a Phase 2 declarative topology to GNS3.

    Steps:
    1. Resolve templates from GNS3 server
    2. Create project (or reuse existing)
    3. Create all nodes
    4. Create all links
    5. Optionally start all nodes

    Returns dict with project_id, node_ids, and rendered plan.
    """
    # Resolve templates
    templates = {t.name.lower(): t for t in await client.list_templates()}
    missing = sorted({n.template for n in nodes if n.template.lower() not in templates})
    if missing:
        available = sorted(t.name for t in templates.values())
        raise GNS3Error(
            f"Templates not found in GNS3: {missing}. Available: {available}"
        )

    # Check existing project
    existing = await client.get_project_by_name(project_name)
    if existing and not reuse_project:
        raise GNS3Error(
            f"Project {project_name!r} already exists ({existing.project_id}). "
            "Choose another name or pass reuse_project=True."
        )

    # Build plan
    link_ends = parse_phase2_links(links)
    plan = {
        "project": project_name,
        "nodes": [f"{n.name} <- {n.template}" for n in nodes],
        "links": [
            f"{a.node}:{a.adapter}/{a.port} <-> {b.node}:{b.adapter}/{b.port}"
            for a, b in link_ends
        ],
    }
    if dry_run:
        return {"dry_run": True, **plan}

    project = existing or await client.create_project(project_name)
    if project.status != "opened":
        project = await client.open_project(project.project_id)

    # Create nodes
    ids: dict[str, str] = {}
    for n in nodes:
        node = await client.create_node_from_template(
            project.project_id,
            templates[n.template.lower()].template_id,
            x=n.position.get("x", 0),
            y=n.position.get("y", 0),
            compute_id=n.compute_id,
            name=n.name,
        )
        ids[n.name] = node.node_id

    # Create links
    for a, b in link_ends:
        await client.create_link(
            project.project_id,
            [
                {
                    "node_id": ids[a.node],
                    "adapter_number": _to_int(a.adapter),
                    "port_number": _to_int(a.port),
                },
                {
                    "node_id": ids[b.node],
                    "adapter_number": _to_int(b.adapter),
                    "port_number": _to_int(b.port),
                },
            ],
        )

    # Start nodes if requested
    if start:
        await client.start_all_nodes(project.project_id)

    return {
        "dry_run": False,
        "project_id": project.project_id,
        "node_ids": ids,
        **plan,
    }

