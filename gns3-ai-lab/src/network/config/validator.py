"""
Config Validator - Lightweight syntax & semantic validation.

Phase 2: Syntax-only checks (fast, 0 extra dependencies).
Phase 3: Can be extended with OPA/Rego or Batfish for semantic validation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class ValidationResult:
    """Result of validating a rendered config."""
    is_valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    vendor: str = "cisco_ios"


class ConfigValidator:
    """
    Validates rendered network configs for common syntax errors.

    Phase 2 checks:
    - Unclosed configuration mode (missing 'end')
    - Duplicate IP addresses across interfaces
    - Invalid interface names for Cisco IOS
    - Unresolved Jinja2 placeholders
    """

    CISCO_INTERFACE_PATTERN = re.compile(
        r"^interface\s+(\S+)", re.IGNORECASE
    )
    IP_ADDRESS_PATTERN = re.compile(
        r"ip address\s+(\d+\.\d+\.\d+\.\d+/\d+)", re.IGNORECASE
    )
    UNRESOLVED_TEMPLATE = re.compile(r"\{\{.*?\}\}")

    def __init__(self, vendor: str = "cisco_ios"):
        self.vendor = vendor

    def validate(self, config: str) -> ValidationResult:
        """Run all validation checks on a config."""
        result = ValidationResult(is_valid=True, vendor=self.vendor)

        self._check_unresolved_placeholders(config, result)
        self._check_config_mode_closed(config, result)
        self._check_duplicate_ips(config, result)
        self._check_invalid_interfaces(config, result)

        return result

    def validate_all(self, configs: dict[str, str]) -> dict[str, ValidationResult]:
        """Validate multiple configs, return mapping of name → result."""
        return {name: self.validate(config) for name, config in configs.items()}

    def _check_unresolved_placeholders(self, config: str, result: ValidationResult) -> None:
        """Check for unrendered Jinja2 variables."""
        for i, line in enumerate(config.splitlines(), 1):
            if self.UNRESOLVED_TEMPLATE.search(line):
                result.errors.append(
                    f"Line {i}: Unresolved template variable: {line.strip()}"
                )
                result.is_valid = False

    def _check_config_mode_closed(self, config: str, result: ValidationResult) -> None:
        """Check that config mode is properly closed with 'end'."""
        lines = config.splitlines()
        has_configure = any(
            "configure terminal" in line.lower() or "conf t" in line.lower() for line in lines
        )
        has_end = any(line.strip() == "end" for line in lines)
        if has_configure and not has_end:
            result.warnings.append(
                "Config mode opened but not closed with 'end'. "
                "Changes may not be saved."
            )

    def _check_duplicate_ips(self, config: str, result: ValidationResult) -> None:
        """Check for duplicate IP addresses within a single config."""
        ips: dict[str, list[int]] = {}
        for i, line in enumerate(config.splitlines(), 1):
            match = self.IP_ADDRESS_PATTERN.search(line)
            if match:
                ip = match.group(1)
                ips.setdefault(ip, []).append(i)
        for ip, lines in ips.items():
            if len(lines) > 1:
                result.errors.append(
                    f"Duplicate IP {ip} on lines: {', '.join(map(str, lines))}"
                )
                result.is_valid = False

    def _check_invalid_interfaces(self, config: str, result: ValidationResult) -> None:
        """Check for Cisco IOS invalid interface names."""
        valid_prefixes = (
            "GigabitEthernet", "FastEthernet", "Loopback", "Vlan",
            "Serial", "Tunnel", "Port-channel"
        )
        for i, line in enumerate(config.splitlines(), 1):
            match = self.CISCO_INTERFACE_PATTERN.match(line.strip())
            if match:
                intf = match.group(1)
                if not any(intf.startswith(p) for p in valid_prefixes):
                    result.warnings.append(
                        f"Line {i}: Unusual interface name '{intf}' for {self.vendor}"
                    )


# Singleton instance
_validator: ConfigValidator | None = None


def get_config_validator(vendor: str = "cisco_ios") -> ConfigValidator:
    """Get or create the ConfigValidator singleton."""
    global _validator
    if _validator is None or _validator.vendor != vendor:
        _validator = ConfigValidator(vendor)
    return _validator
