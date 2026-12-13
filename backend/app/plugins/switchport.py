"""Switch port configuration (mode, access, native and allowed VLANs) and the MAC address
table, from the CLI of Cisco IOS / IOS-XE, NX-OS and Arista EOS.

``show interface(s) switchport`` prints the same blocks on the three ("Name: ...", then
"Key: value" lines), so one parser reads them all; the MAC tables go through the
community TextFSM templates."""

from __future__ import annotations

import re

from ntc_templates.parse import parse_output

from app.compute.base import norm_mac
from app.plugins.base import MacEntryInfo, SwitchPortInfo
from app.vlans import normalize, vlan_id

_KEY = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 ./()-]*?)\s*:\s*(.*?)\s*$")


def _mode(operational: str | None, administrative: str | None) -> str | None:
    for value in (operational, administrative):
        text = (value or "").lower()
        if "trunk" in text:
            return "trunk"
        if "access" in text:
            return "access"
        if "routed" in text:
            return "routed"
        if "fex" in text or "dot1q-tunnel" in text or "tunnel" in text:
            return "other"
    return None


def parse_switchports(output: str | None) -> list[SwitchPortInfo]:
    ports: list[SwitchPortInfo] = []
    block: dict[str, str] = {}
    last: str | None = None

    def flush() -> None:
        name = block.get("name")
        if not name:
            return
        enabled = block.get("switchport", "enabled").lower().startswith("enabled")
        if not enabled:
            ports.append(SwitchPortInfo(name=name, mode="routed"))
            return
        mode = _mode(block.get("operational mode"), block.get("administrative mode"))
        allowed = block.get("trunking vlans allowed") or block.get("trunking vlans enabled")
        trunk = mode == "trunk"
        ports.append(
            SwitchPortInfo(
                name=name,
                mode=mode,
                # Only what the mode uses: an access port's "native VLAN" is configuration
                # waiting for a trunk, not something it carries.
                access_vlan=None if trunk else vlan_id(block.get("access mode vlan")),
                native_vlan=vlan_id(block.get("trunking native mode vlan")) if trunk else None,
                allowed_vlans=normalize(allowed) if trunk and allowed else None,
                voice_vlan=vlan_id(block.get("voice vlan")),
            )
        )

    for line in (output or "").splitlines():
        if not line.strip():
            last = None
            continue
        if line.startswith("Name:"):
            flush()
            block = {"name": line.split(":", 1)[1].strip()}
            last = None
            continue
        match = _KEY.match(line)
        if match and not re.fullmatch(r"[\d,\- ]+", line.strip()):
            last = match.group(1).lower()
            block[last] = match.group(2)
        elif last and re.fullmatch(r"\s+[\d,\-]+", line):
            # IOS wraps a long VLAN list onto the next lines.
            block[last] += line.strip()
    flush()
    return ports


def parse_mac_table(platform: str, output: str | None) -> list[MacEntryInfo]:
    if not output or not output.strip():
        return []
    try:
        rows = parse_output(platform=platform, command="show mac address-table", data=output)
    except Exception:
        return []  # an unreadable table is skipped, not a failed discovery
    out = []
    for row in rows:
        mac = norm_mac(row.get("mac_address") or row.get("destination_address"))
        ports = row.get("destination_port") or row.get("ports") or []
        port = ports[0] if isinstance(ports, list) and ports else ports or None
        kind = (row.get("type") or "").lower()
        if not mac or not port or kind not in ("dynamic", "static") or port.upper() == "CPU":
            continue
        if "(R)" in port or port.lower().startswith(("sup-", "router", "switch")):
            continue  # the switch's own (routed / supervisor) MACs
        vlan = vlan_id(row.get("vlan_id"))
        out.append(MacEntryInfo(mac=mac, vlan=vlan, port=port, static=kind == "static"))
    return out
