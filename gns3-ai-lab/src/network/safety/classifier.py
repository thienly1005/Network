"""
Command Safety Classifier - core safety enforcement for network automation.

Levels (ordered by severity):
    SAFE        read-only, no side effects            (show, ping, ...)
    CAUTION     reversible but may affect the device  (debug, telnet hop, ...)
    DANGEROUS   configuration change / outage risk    (config mode, shutdown, ...)
    DESTRUCTIVE irreversible or state-wiping          (reload, write erase, ...)
    FORBIDDEN   never executable, even with approval  (host-level destructive ops)

Design rules
------------
* **Fail closed**: a command that matches no known-safe verb is treated as
  DANGEROUS ("unrecognized"), never as SAFE.
* SAFE is *anchored*: only commands that START with a read-only verb can be SAFE.
  Everything after a ``|`` output filter is ignored for matching (so
  ``show run | include shutdown`` stays SAFE) except output redirection
  (``| redirect flash:x``) which writes to the device and is flagged.
* Multi-command input (``;``, ``&&``, newlines, ``||``) is split and every part
  is classified; the highest severity wins.
* Extra patterns from ``.cline/forbidden_patterns.yaml`` can only *raise*
  severity, never lower it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import yaml


class SafetyLevel(Enum):
    """Command safety levels, ordered by severity."""

    SAFE = "SAFE"
    CAUTION = "CAUTION"
    DANGEROUS = "DANGEROUS"
    DESTRUCTIVE = "DESTRUCTIVE"
    FORBIDDEN = "FORBIDDEN"


_SEVERITY: dict[SafetyLevel, int] = {
    SafetyLevel.SAFE: 0,
    SafetyLevel.CAUTION: 1,
    SafetyLevel.DANGEROUS: 2,
    SafetyLevel.DESTRUCTIVE: 3,
    SafetyLevel.FORBIDDEN: 4,
}

PatternList = list[tuple[str, str]]


@dataclass
class CommandClassification:
    """Result of classifying a single command."""

    command: str
    level: SafetyLevel
    reason: str
    patterns_matched: list[str] = field(default_factory=list)
    requires_approval: bool = False
    rollback_hint: str | None = None
    impact_radius: str | None = None

    @property
    def blocked(self) -> bool:
        """True when the command may never be executed."""
        return self.level == SafetyLevel.FORBIDDEN


class CommandClassifier:
    """Classifies network commands by safety level using regex patterns."""

    # Commands that are read-only when they are the FIRST token(s) of the line.
    SAFE_PREFIX = re.compile(
        r"^(show|sh|display|ping|traceroute|tracert|terminal\s+(length|width)|"
        r"get|list|describe|dir|more|verify\s+/md5)\b"
    )

    # Output redirection on the device (writes files) - checked even for show.
    REDIRECT = re.compile(r"\|\s*(redirect|tee|append)\b")

    PATTERNS: dict[SafetyLevel, PatternList] = {
        SafetyLevel.FORBIDDEN: [
            (r"\b(rm\s+-rf|dd\s+if=|mkfs\.|fdisk)\b", "Destructive host filesystem op"),
        ],
        SafetyLevel.DESTRUCTIVE: [
            (
                r"\b(write\s+erase|erase\s+(startup-config|nvram:|flash:|all))\b",
                "Erases config/storage",
            ),
            (r"\b(reload|reboot|poweroff|halt)\b", "Reboots/halts device"),
            (r"\b(factory-reset|reset\s+to\s+factory)\b", "Factory reset"),
            (
                r"\b(format\s+\S+|delete\s+(/\S+\s+)*(flash|nvram|bootflash|disk\d?):)",
                "Formats/deletes storage",
            ),
            (r"\b(request\s+system\s+(zeroize|reboot|halt))\b", "Junos system wipe/reboot"),
        ],
        SafetyLevel.DANGEROUS: [
            (r"\b(configure\s+terminal|configure|config\s+t|conf\s+t)\b", "Enters config mode"),
            (r"\b(write\s+memory|write|wr\s+mem|wr|copy\s+run\w*\s+start\w*)\b", "Saves config"),
            (r"\bcopy\s+\S+\s+(running-config|startup-config)\b", "Overwrites config from file"),
            (r"^no\s+\S+", "Negates (removes) configuration"),
            (r"\b(shutdown)\b", "Shuts interface/process (traffic impact)"),
            (r"\b(clear)\b", "Clears counters/protocol state"),
            (r"\b(delete|erase|rollback)\b", "Deletes data/config"),
            (
                r"\b(username\s+\S+|enable\s+(secret|password)|snmp-server\s+community)\b",
                "Changes credentials",
            ),
        ],
        SafetyLevel.CAUTION: [
            (r"^(debug|undebug)\b", "Debug (CPU/memory impact)"),
            (r"\b(monitor\s+session)\b", "SPAN/ERSPAN session"),
            (r"^(test|simulate|validate|dry-run)\b", "Test/simulation command"),
            (r"^(telnet|ssh)\b", "Opens session to another host"),
            (r"^(copy|tftp|ftp|scp)\b", "File transfer"),
        ],
    }

    VENDOR_PATTERNS: dict[str, dict[SafetyLevel, PatternList]] = {
        "cisco_ios": {
            SafetyLevel.DANGEROUS: [
                (r"\bip\s+route\s+0\.0\.0\.0\s+0\.0\.0\.0\b", "Default route change"),
                (r"\brouter\s+(bgp|ospf|eigrp|isis)\s+\d+\b", "Routing process change"),
            ],
        },
        "cisco_nxos": {
            SafetyLevel.DANGEROUS: [
                (r"\bvpc\s+\d+\b", "vPC config change"),
                (r"\bfabricpath\b", "FabricPath change"),
            ],
        },
        "juniper_junos": {
            SafetyLevel.DANGEROUS: [
                (r"\bdelete\s+protocols\b", "Deletes all protocols"),
                (r"\brollback\s+0\b", "Rollback to last commit"),
                (r"\bcommit\b", "Commits configuration"),
            ],
        },
    }

    def __init__(self, config_path: Path | None = None):
        # Extra patterns loaded from YAML: {level_value: [(regex, description)]}
        self.custom_patterns: dict[str, PatternList] = {}
        self.custom_vendor_patterns: dict[str, dict[str, PatternList]] = {}
        if config_path and Path(config_path).exists():
            self.load_custom_patterns(Path(config_path))

    # ------------------------------------------------------------------
    # YAML loading
    # ------------------------------------------------------------------

    @staticmethod
    def _to_pairs(items: object) -> PatternList:
        """Accept [{pattern, description}] or [[pattern, description]] entries."""
        if not isinstance(items, (list, tuple)):
            return []
        pairs: PatternList = []
        for item in items:
            if isinstance(item, dict) and "pattern" in item:
                pairs.append((str(item["pattern"]), str(item.get("description", "custom"))))
            elif isinstance(item, (list, tuple)) and item:
                pairs.append((str(item[0]), str(item[1]) if len(item) > 1 else "custom"))
            elif isinstance(item, str):
                pairs.append((item, "custom"))
        return pairs

    def load_custom_patterns(self, config_path: Path) -> None:
        """Load extra patterns from YAML (see .cline/forbidden_patterns.yaml).

        SAFE entries are ignored on purpose: custom patterns may only raise severity.
        Invalid regexes are skipped (with the entry kept out) rather than crashing.
        """
        with open(config_path, encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        patterns = config.get("patterns", {}) or {}
        valid_levels = {lv.value for lv in SafetyLevel if lv != SafetyLevel.SAFE}

        for level_name, items in patterns.items():
            if level_name in valid_levels:
                self.custom_patterns[level_name] = self._compile_check(self._to_pairs(items))
            elif level_name == "VENDOR_SPECIFIC" and isinstance(items, dict):
                for vendor, per_level in items.items():
                    for lvl, vitems in (per_level or {}).items():
                        if lvl in valid_levels:
                            self.custom_vendor_patterns.setdefault(vendor, {})[lvl] = (
                                self._compile_check(self._to_pairs(vitems))
                            )

    @staticmethod
    def _compile_check(pairs: PatternList) -> PatternList:
        ok: PatternList = []
        for pattern, desc in pairs:
            try:
                re.compile(pattern)
            except re.error:
                continue
            ok.append((pattern, desc))
        return ok

    # ------------------------------------------------------------------
    # Classification
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize(command: str) -> str:
        return re.sub(r"\s+", " ", command.strip().lower())

    @staticmethod
    def _split_compound(command: str) -> list[str]:
        """Split on newlines, ';', '&&' and '||' so hidden sub-commands are seen."""
        parts = re.split(r"[\r\n;]+|&&|\|\|", command)
        return [p.strip() for p in parts if p.strip()]

    def _patterns_for(self, level: SafetyLevel, vendor: str) -> PatternList:
        patterns = list(self.PATTERNS.get(level, []))
        patterns.extend(self.VENDOR_PATTERNS.get(vendor, {}).get(level, []))
        patterns.extend(self.custom_patterns.get(level.value, []))
        patterns.extend(self.custom_vendor_patterns.get(vendor, {}).get(level.value, []))
        return patterns

    def classify(self, command: str, vendor: str = "generic") -> CommandClassification:
        """Classify a command (or compound command). Highest severity wins."""
        parts = self._split_compound(command)
        if not parts:
            return CommandClassification(
                command=command,
                level=SafetyLevel.CAUTION,
                reason="Empty command",
                requires_approval=False,
            )
        if len(parts) > 1:
            subs = [self._classify_single(p, vendor) for p in parts]
            worst = max(subs, key=lambda c: _SEVERITY[c.level])
            matched = [m for s in subs for m in s.patterns_matched]
            return self._finalize(
                command,
                worst.level,
                f"Compound command; worst part: {worst.reason}",
                list(dict.fromkeys(matched)),
                vendor,
            )
        return self._classify_single(parts[0], vendor, original=command)

    def _classify_single(
        self, command: str, vendor: str, original: str | None = None
    ) -> CommandClassification:
        norm = self._normalize(command)
        shown = original if original is not None else command
        is_safe_verb = bool(self.SAFE_PREFIX.match(norm))
        # For read-only verbs ignore everything after the first output filter pipe.
        target = norm.split("|", 1)[0].strip() if is_safe_verb else norm

        matched: list[str] = []
        highest = SafetyLevel.SAFE
        reasons: list[str] = []

        for level in (
            SafetyLevel.FORBIDDEN,
            SafetyLevel.DESTRUCTIVE,
            SafetyLevel.DANGEROUS,
            SafetyLevel.CAUTION,
        ):
            if is_safe_verb and level != SafetyLevel.FORBIDDEN:
                # A read-only verb cannot change state, so words such as "reload" in
                # "show reload" or "clear" in "show logging | include clear" must not
                # trip the DESTRUCTIVE/DANGEROUS/CAUTION word patterns. Only FORBIDDEN
                # patterns and output redirection (checked below) still apply.
                continue
            for pattern, desc in self._patterns_for(level, vendor):
                if re.search(pattern, target, re.IGNORECASE):
                    matched.append(f"{level.value}: {desc}")
                    if _SEVERITY[level] > _SEVERITY[highest]:
                        highest = level
                        reasons = [desc]
                    elif level == highest:
                        reasons.append(desc)

        if is_safe_verb and self.REDIRECT.search(norm):
            matched.append("DANGEROUS: Output redirected to device storage")
            if _SEVERITY[SafetyLevel.DANGEROUS] > _SEVERITY[highest]:
                highest = SafetyLevel.DANGEROUS
                reasons = ["Output redirected to device storage"]

        if highest == SafetyLevel.SAFE and not is_safe_verb:
            # Fail closed: unknown command is treated as a config change.
            highest = SafetyLevel.DANGEROUS
            reasons = ["Unrecognized command (fail-closed: assumed config change)"]
            matched.append("DANGEROUS: Unrecognized command")

        return self._finalize(
            shown,
            highest,
            "; ".join(dict.fromkeys(reasons)) or "Read-only command",
            list(dict.fromkeys(matched)),
            vendor,
        )

    def _finalize(
        self,
        command: str,
        level: SafetyLevel,
        reason: str,
        matched: list[str],
        vendor: str,
    ) -> CommandClassification:
        rollback_hint = None
        impact = None
        if _SEVERITY[level] >= _SEVERITY[SafetyLevel.DANGEROUS]:
            rollback_hint = self._generate_rollback_hint(command, vendor)
            impact = self._estimate_impact_radius(command)
        return CommandClassification(
            command=command,
            level=level,
            reason=reason,
            patterns_matched=matched,
            requires_approval=level in (SafetyLevel.DANGEROUS, SafetyLevel.DESTRUCTIVE),
            rollback_hint=rollback_hint,
            impact_radius=impact,
        )

    def classify_batch(
        self, commands: list[str], vendor: str = "generic"
    ) -> list[CommandClassification]:
        """Classify multiple commands."""
        return [self.classify(cmd, vendor) for cmd in commands]

    def get_highest_level(self, classifications: list[CommandClassification]) -> SafetyLevel:
        """Get highest severity from a batch of classifications."""
        if not classifications:
            return SafetyLevel.SAFE
        return max(classifications, key=lambda c: _SEVERITY[c.level]).level

    @staticmethod
    def _severity(level: SafetyLevel) -> int:
        return _SEVERITY.get(level, 0)

    @staticmethod
    def _generate_rollback_hint(command: str, vendor: str) -> str:
        """Best-effort rollback hint for a single command."""
        if re.search(r"[;\r\n]|&&|\|\|", command):
            return "Manual rollback required (compound command)"
        cmd = " ".join(command.lower().split())
        if cmd.startswith("no "):
            return cmd[3:]  # re-apply the negated command (original form unknown)
        if cmd == "shutdown":
            return "no shutdown"
        if cmd == "no shutdown":
            return "shutdown"
        if "configure terminal" in cmd or cmd in ("conf t", "config t"):
            return "end / exit (discard changes)"
        if cmd.startswith(("router ", "interface ", "ip ", "vlan ", "access-list ")):
            return f"no {cmd}"
        return "Manual rollback required"

    @staticmethod
    def _estimate_impact_radius(command: str) -> str:
        """Estimate blast radius of a command."""
        cmd = command.lower()
        if any(x in cmd for x in ("router bgp", "router ospf", "router isis", "router eigrp")):
            return "autonomous_system"
        if "vlan" in cmd:
            return "broadcast_domain"
        if "interface" in cmd:
            return "single_link"
        if "vrf" in cmd:
            return "vpn_instance"
        return "single_device"


_classifier: CommandClassifier | None = None


def default_config_path() -> Path:
    """Default location of the YAML pattern file (project root / .cline)."""
    return Path(__file__).resolve().parents[3] / ".cline" / "forbidden_patterns.yaml"


def get_classifier(config_path: Path | None = None) -> CommandClassifier:
    """Get or create the singleton CommandClassifier (loads default YAML if present)."""
    global _classifier
    if _classifier is None:
        _classifier = CommandClassifier(config_path or default_config_path())
    return _classifier


def reset_classifier() -> None:
    """Drop the cached singleton (useful in tests)."""
    global _classifier
    _classifier = None
