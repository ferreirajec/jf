"""Normalising the names networks use for the same thing in different ways: interface
abbreviations (Te1/1/1 vs TenGigabitEthernet1/1/1) and host names (FQDN vs short name,
NX-OS ``name(serial)`` CDP ids)."""

from __future__ import annotations

import re

# Longest first, so "TwentyFiveGigE" wins over "Tw" and "Te" is not read as "T".
_INTERFACE_PREFIXES = {
    "hundredgigabitethernet": "hundredgige",
    "hundredgige": "hundredgige",
    "hu": "hundredgige",
    "fortygigabitethernet": "fortygige",
    "fortygige": "fortygige",
    "fo": "fortygige",
    "twentyfivegigabitethernet": "twentyfivegige",
    "twentyfivegige": "twentyfivegige",
    "twe": "twentyfivegige",
    "tengigabitethernet": "tengige",
    "tengige": "tengige",
    "te": "tengige",
    "twogigabitethernet": "twogige",
    "tw": "twogige",
    "gigabitethernet": "gige",
    "gige": "gige",
    "gi": "gige",
    "fastethernet": "fastethernet",
    "fa": "fastethernet",
    "ethernet": "ethernet",
    "eth": "ethernet",
    "et": "ethernet",
    "e": "ethernet",
    "port-channel": "port-channel",
    "po": "port-channel",
    "management": "management",
    "mgmt": "management",
    "ma": "management",
}
_SPLIT = re.compile(r"^([a-z\-]+)\s*([\d/.:]+)$")


def normalize_port(name: str | None) -> str | None:
    """``Te1/1/1`` and ``TenGigabitEthernet1/1/1`` -> ``tengige1/1/1``. Names that do
    not look like an interface (MAC addresses, descriptions) are only lower-cased."""
    if not name:
        return None
    value = name.strip().lower()
    match = _SPLIT.match(value)
    if not match:
        return value
    prefix, number = match.groups()
    return _INTERFACE_PREFIXES.get(prefix, prefix) + number


_SERIAL_SUFFIX = re.compile(r"\([^)]*\)$")


def short_name(name: str | None) -> str | None:
    """``core-sw-01.example.net`` and ``core-sw-01(FDO123)`` -> ``core-sw-01``."""
    if not name:
        return None
    value = _SERIAL_SUFFIX.sub("", name.strip()).strip().lower()
    if not value:
        return None
    # An IP address is not a host name: keep it whole.
    if re.fullmatch(r"[\d.]+|[0-9a-f:]+", value):
        return value
    return value.split(".")[0]
