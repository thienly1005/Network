"""Validate lab topology YAML files and rendered configs (used by pre-commit and CI).

Usage: python scripts/check_labs.py [file ...]     (no args = every labs/*/topology.yaml)
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.gns3.topology import Phase2TopologySpec, load_topology_spec  # noqa: E402
from src.network.config.builder import ConfigBuilder  # noqa: E402
from src.network.config.validator import ConfigValidator  # noqa: E402


def main(argv: list[str]) -> int:
    files = [Path(a) for a in argv] or sorted(ROOT.glob("labs/*/topology.y*ml"))
    bad = 0
    builder = ConfigBuilder()
    for f in files:
        try:
            spec = load_topology_spec(f)
            if isinstance(spec, Phase2TopologySpec):
                configs = builder.build_all(spec.nodes)
                vendor = str(spec.project.get("vendor", "cisco_ios"))
                validator = ConfigValidator(vendor)
                for node_name, cfg in configs.items():
                    res = validator.validate(cfg)
                    if not res.is_valid:
                        raise ValueError(f"{node_name}: {'; '.join(res.errors)}")
                    forbidden = builder.has_forbidden_lines(cfg, vendor)
                    if forbidden:
                        raise ValueError(f"{node_name} forbidden command: {'; '.join(forbidden)}")
                print(
                    f"OK   {f}  (phase2: {len(spec.nodes)} nodes, "
                    f"{len(spec.links)} links, {len(configs)} configs)"
                )
            else:
                print(f"OK   {f}  (phase1: {len(spec.nodes)} nodes, {len(spec.links)} links)")
        except Exception as exc:  # noqa: BLE001
            bad += 1
            print(f"FAIL {f}: {exc}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
