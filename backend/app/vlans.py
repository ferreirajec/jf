"""VLAN lists as switches print them ("10,20,100-110", "ALL", "none") and the checks on them."""

from __future__ import annotations

import re

MAX_VLAN = 4094
_PART = re.compile(r"^(\d+)(?:-(\d+))?$")


def normalize(expr: str | None) -> str:
    """``ALL`` -> ``1-4094``, ``none`` -> ``""``, spaces and line wraps removed, ranges
    merged and sorted: ``"20, 10,11-12"`` -> ``"10-12,20"``."""
    return to_text(ranges(expr))


def ranges(expr: str | None) -> list[tuple[int, int]]:
    """The VLAN ranges of an expression, sorted and merged. Unknown words count as none."""
    text = re.sub(r"\s+", "", (expr or "")).lower()
    if text in ("all", "1-4094", "1-4095"):
        return [(1, MAX_VLAN)]
    out: list[tuple[int, int]] = []
    for part in text.split(","):
        match = _PART.match(part)
        if not match:
            continue
        lo = int(match.group(1))
        hi = int(match.group(2) or lo)
        lo, hi = min(lo, hi), min(max(lo, hi), MAX_VLAN)
        if lo <= MAX_VLAN:
            out.append((lo, hi))
    out.sort()
    merged: list[tuple[int, int]] = []
    for lo, hi in out:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def to_text(parts: list[tuple[int, int]]) -> str:
    return ",".join(f"{lo}" if lo == hi else f"{lo}-{hi}" for lo, hi in parts)


def contains(expr: str | None, vlan: int) -> bool:
    return any(lo <= vlan <= hi for lo, hi in ranges(expr))


def vlan_id(value: str | int | None) -> int | None:
    """``"10 (MGMT)"`` -> 10; ``"1 (default)"`` -> 1; ``"none"`` -> None."""
    if isinstance(value, int):
        return value
    match = re.match(r"\s*(\d+)", value or "")
    return int(match.group(1)) if match else None


def tagged(host_vlans: list[str] | None) -> list[int]:
    """The single VLANs a host tags on a NIC (port groups, VMkernel). Trunk port groups
    ("trunk", "0-4094") say nothing about what the switch must allow and are left out."""
    out = []
    for v in host_vlans or ():
        if v.isdigit() and 0 < int(v) <= MAX_VLAN:
            out.append(int(v))
    return sorted(set(out))


def port_issues(
    host_vlans: list[str] | None,
    mode: str | None,
    access_vlan: int | None,
    native_vlan: int | None,
    allowed: str | None,
) -> list[str]:
    """What is wrong between the VLANs a host uses on a NIC and the switch port it is
    plugged into. Empty when they agree (or when there is nothing to compare)."""
    want = tagged(host_vlans)
    if not want or mode is None:
        return []
    if mode == "access":
        # An access port carries one VLAN, untagged: what the host tags is dropped, or
        # passed only by some switches when the tag equals the access VLAN.
        where = f"VLAN {access_vlan}" if access_vlan is not None else "VLAN ?"
        return [
            f"host tags VLAN {', '.join(map(str, want))} but the switch port is an access "
            f"port ({where}, untagged)"
        ]
    if mode == "trunk":
        missing = [v for v in want if not contains(allowed, v)]
        issues = []
        if missing:
            issues.append(
                f"VLAN {', '.join(map(str, missing))} not allowed on the trunk "
                f"(allowed: {allowed or 'none'})"
            )
        if native_vlan is not None and native_vlan in want and native_vlan != 1:
            issues.append(
                f"VLAN {native_vlan} is the trunk's native VLAN: the switch sends it "
                "untagged, but the host tags it"
            )
        return issues
    if mode == "routed":
        return ["the switch port is a routed port (no switchport)"]
    return []
