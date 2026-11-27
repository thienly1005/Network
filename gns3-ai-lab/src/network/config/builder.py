"""
Config Builder Engine - Render Jinja2 templates into device configs.

Integrates with the Safety Layer: every generated config is validated
before being submitted as a ChangeRequest.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, TemplateError, select_autoescape

from ...gns3.topology import Phase2NodeSpec, Phase2TopologySpec
from ..safety import CommandClassifier, SafetyLevel, get_classifier

NodeSpec = Phase2NodeSpec
TopologySpec = Phase2TopologySpec

__all__ = ["ConfigBuilder", "NodeSpec", "TopologySpec", "get_config_builder"]


class ConfigBuilder:
    """
    Renders Jinja2 templates into device configurations.

    Parameters
    ----------
    template_dir : Path
        Directory containing Jinja2 templates (e.g., templates/cisco/ios/).
    auto_validate : bool
        If True, run safety classifier on every rendered config.
    """

    def __init__(self, template_dir: Path | None = None, auto_validate: bool = True):
        self.template_dir = template_dir or (Path(__file__).parent / "templates")
        self.auto_validate = auto_validate
        self.classifier: CommandClassifier = get_classifier()
        self._env: Environment | None = None

    @property
    def env(self) -> Environment:
        if self._env is None:
            self._env = Environment(
                loader=FileSystemLoader(str(self.template_dir)),
                autoescape=select_autoescape(disabled_extensions=("j2",)),
                keep_trailing_newline=True,
            )
        return self._env

    def build_node_config(self, node: NodeSpec) -> str:
        """Render a single node's config from its Jinja2 template."""
        if not node.config_template:
            raise ValueError(f"Node {node.name!r} has no config_template defined")
        try:
            template = self.env.get_template(node.config_template)
            return template.render(**node.variables, ansible_date_time=self._mock_date())
        except TemplateError as exc:
            raise ValueError(f"Template render failed for {node.name}: {exc}") from exc

    def build_all(self, nodes: Sequence[NodeSpec]) -> dict[str, str]:
        """Render configs for all nodes that specify a config_template."""
        configs: dict[str, str] = {}
        for node in nodes:
            if node.config_template:
                configs[node.name] = self.build_node_config(node)
        return configs

    def validate_config(self, config: str, vendor: str = "cisco_ios") -> list[dict[str, Any]]:
        """Classify every line in a config using the Safety Classifier."""
        results: list[dict[str, Any]] = []
        for line in config.splitlines():
            line = line.strip()
            if not line or line.startswith("!"):
                continue
            cls = self.classifier.classify(line, vendor)
            if cls.requires_approval:
                results.append({
                    "line": line,
                    "level": cls.level.value,
                    "reason": cls.reason,
                    "rollback_hint": cls.rollback_hint,
                    "impact_radius": cls.impact_radius,
                })
        return results

    @staticmethod
    def config_to_commands(config: str) -> list[str]:
        """Extract pushable CLI config lines (strip comments, blanks, and outer conf t/end)."""
        lines: list[str] = []
        for raw in config.splitlines():
            line = raw.rstrip()
            stripped = line.strip()
            if not stripped or stripped.startswith("!"):
                continue
            if stripped.lower() in ("configure terminal", "conf t", "end"):
                continue
            lines.append(line)
        return lines

    @staticmethod
    def has_forbidden_lines(config: str, vendor: str = "cisco_ios") -> list[str]:
        """Return any lines classified as FORBIDDEN."""
        clf = get_classifier()
        bad: list[str] = []
        for raw in config.splitlines():
            stripped = raw.strip()
            if not stripped or stripped.startswith("!"):
                continue
            res = clf.classify(stripped, vendor)
            if res.level == SafetyLevel.FORBIDDEN:
                bad.append(f"{stripped}: {res.reason}")
        return bad

    @staticmethod
    def _mock_date() -> dict[str, str]:
        """Mock ansible_date_time for template rendering."""
        now = datetime.now(timezone.utc)
        return {
            "iso8601": now.isoformat(),
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "tz": "UTC",
        }


# Singleton instance
_builder: ConfigBuilder | None = None


def get_config_builder(template_dir: Path | None = None) -> ConfigBuilder:
    """Get or create the ConfigBuilder singleton."""
    global _builder
    if _builder is None or (template_dir is not None and _builder.template_dir != template_dir):
        _builder = ConfigBuilder(template_dir)
    return _builder
