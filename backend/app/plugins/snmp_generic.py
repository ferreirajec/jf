"""Vendor-neutral SNMP discovery: SNMPv2-MIB system group, ENTITY-MIB and LLDP-MIB."""

from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING, ClassVar

from app.plugins.base import (
    DiscoveryResult,
    NeighborInfo,
    PluginCapability,
    PluginCategory,
    PluginMetadata,
    SnmpDiscoveryPlugin,
    enterprise_number,
)
from app.plugins.registry import GENERIC_SNMP, register_plugin

if TYPE_CHECKING:
    from app.discovery.snmp import SnmpClient, Value

SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"
SYS_LOCATION = "1.3.6.1.2.1.1.6.0"

ENT_PHYSICAL = "1.3.6.1.2.1.47.1.1.1.1"  # entPhysicalEntry
ENT_CLASS, ENT_SOFTWARE_REV, ENT_SERIAL, ENT_MODEL = 5, 10, 11, 13
ENT_CLASS_CHASSIS = 3

LLDP_LOC_PORT = "1.0.8802.1.1.2.1.3.7.1"  # lldpLocPortEntry
LLDP_REM = "1.0.8802.1.1.2.1.4.1.1"  # lldpRemEntry
LLDP_REM_MAN_ADDR_IF_SUBTYPE = "1.0.8802.1.1.2.1.4.2.1.3"  # lldpRemManAddrIfSubtype

# IANA private enterprise numbers -> vendor name.
ENTERPRISE_VENDORS = {
    2: "IBM",
    9: "Cisco",
    11: "HPE",
    232: "HPE",
    311: "Microsoft",
    674: "Dell",
    789: "NetApp",
    1588: "Brocade",
    1916: "Extreme",
    1991: "Brocade",
    2011: "Huawei",
    2636: "Juniper",
    3375: "F5",
    4526: "Netgear",
    6027: "Dell",
    6876: "VMware",
    8072: "Net-SNMP",
    12356: "Fortinet",
    14823: "Aruba",
    25461: "Palo Alto Networks",
    25506: "HPE",
    30065: "Arista",
}


def text(value: Value) -> str | None:
    """Decode an SNMP value to text; non-printable octet strings become colon hex."""
    if value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip() or None
    try:
        decoded = value.decode("utf-8")
    except UnicodeDecodeError:
        return hex_string(value)
    decoded = decoded.rstrip("\x00").strip()
    if decoded and decoded.isprintable():
        return decoded
    return hex_string(value) if value else None


def hex_string(value: bytes) -> str:
    return ":".join(f"{b:02x}" for b in value)


def _index(oid: str, base: str, column: int) -> tuple[int, ...] | None:
    prefix = f"{base}.{column}."
    if not oid.startswith(prefix):
        return None
    return tuple(int(x) for x in oid[len(prefix) :].split("."))


def _column(rows: dict[str, Value], base: str, column: int) -> dict[tuple[int, ...], Value]:
    out = {}
    for oid, value in rows.items():
        idx = _index(oid, base, column)
        if idx is not None:
            out[idx] = value
    return out


def _lldp_id(subtype: Value, value: Value, mac_subtypes: tuple[int, ...]) -> str | None:
    """Render an LLDP chassis or port id according to its subtype."""
    if value is None:
        return None
    if isinstance(value, bytes) and subtype in mac_subtypes and len(value) == 6:
        return hex_string(value)
    return text(value)


@register_plugin
class GenericSnmpPlugin(SnmpDiscoveryPlugin):
    metadata: ClassVar[PluginMetadata] = PluginMetadata(
        name=GENERIC_SNMP,
        version="1.0.0",
        vendor="any",
        category=PluginCategory.GENERIC,
        capabilities=(
            PluginCapability.DISCOVER_DEVICES,
            PluginCapability.DISCOVER_NEIGHBORS,
            PluginCapability.COLLECT_INVENTORY,
        ),
        description="Standard MIBs: system group, ENTITY-MIB inventory, LLDP neighbours.",
    )

    # Vendor plugins override these two hooks.
    firmware_patterns: ClassVar[tuple[str, ...]] = ()
    default_device_type: ClassVar[str | None] = None

    async def extra_firmware(self, client: SnmpClient) -> str | None:
        """Vendor-specific firmware lookup, tried before parsing sysDescr."""
        return None

    def parse_firmware(self, sys_description: str | None) -> str | None:
        if not sys_description:
            return None
        for pattern in self.firmware_patterns:
            match = re.search(pattern, sys_description, re.IGNORECASE)
            if match:
                return match.group(1).rstrip(",")
        return None

    async def discover(self, client: SnmpClient) -> DiscoveryResult:
        system = await client.get(SYS_DESCR, SYS_OBJECT_ID, SYS_UPTIME, SYS_NAME, SYS_LOCATION)
        sys_object_id = text(system.get(SYS_OBJECT_ID))
        sys_descr = text(system.get(SYS_DESCR))
        uptime = system.get(SYS_UPTIME)

        result = DiscoveryResult(
            sys_name=text(system.get(SYS_NAME)),
            sys_description=sys_descr,
            sys_object_id=sys_object_id,
            sys_location=text(system.get(SYS_LOCATION)),
            uptime_seconds=uptime // 100 if isinstance(uptime, int) else None,
            vendor=ENTERPRISE_VENDORS.get(enterprise_number(sys_object_id) or -1),
            device_type=self.default_device_type,
        )

        chassis = await self.chassis_inventory(client)
        result.model = chassis.get("model")
        result.serial_number = chassis.get("serial")
        result.firmware_version = (
            await self.extra_firmware(client)
            or self.parse_firmware(sys_descr)
            or chassis.get("software")
        )
        result.neighbors = await self.lldp_neighbors(client)
        return result

    async def chassis_inventory(self, client: SnmpClient) -> dict[str, str | None]:
        rows = await client.walk(ENT_PHYSICAL)
        if not rows:
            return {}
        classes = _column(rows, ENT_PHYSICAL, ENT_CLASS)
        chassis = sorted(i for i, c in classes.items() if c == ENT_CLASS_CHASSIS)
        index = chassis[0] if chassis else min(classes, default=None)
        if index is None:
            return {}

        def col(c: int) -> str | None:
            return text(rows.get(f"{ENT_PHYSICAL}.{c}.{'.'.join(map(str, index))}"))

        return {
            "model": col(ENT_MODEL),
            "serial": col(ENT_SERIAL),
            "software": col(ENT_SOFTWARE_REV),
        }

    async def lldp_neighbors(self, client: SnmpClient) -> list[NeighborInfo]:
        remote = await client.walk(LLDP_REM)
        if not remote:
            return []
        local = await client.walk(LLDP_LOC_PORT)
        man_addr = await client.walk(LLDP_REM_MAN_ADDR_IF_SUBTYPE)

        loc_subtype = _column(local, LLDP_LOC_PORT, 2)
        loc_id = _column(local, LLDP_LOC_PORT, 3)
        loc_desc = _column(local, LLDP_LOC_PORT, 4)

        def local_port(num: int) -> str | None:
            key = (num,)
            return _lldp_id(loc_subtype.get(key), loc_id.get(key), (3,)) or text(loc_desc.get(key))

        addresses: dict[tuple[int, ...], str] = {}
        for oid in man_addr:
            idx = _index(oid, "1.0.8802.1.1.2.1.4.2.1", 3)
            if not idx or len(idx) < 5:
                continue
            key, family, length, raw = idx[:3], idx[3], idx[4], bytes(idx[5:])
            if len(raw) != length:
                continue
            if family == 1 and length == 4:
                addresses.setdefault(key, str(ipaddress.IPv4Address(raw)))
            elif family == 2 and length == 16:
                addresses.setdefault(key, str(ipaddress.IPv6Address(raw)))

        cols = {c: _column(remote, LLDP_REM, c) for c in range(4, 11)}
        neighbors = []
        for key in sorted(cols[5].keys() | cols[9].keys()):
            neighbors.append(
                NeighborInfo(
                    local_port=local_port(key[1]),
                    remote_chassis_id=_lldp_id(cols[4].get(key), cols[5].get(key), (4,)),
                    remote_port=_lldp_id(cols[6].get(key), cols[7].get(key), (3,)),
                    remote_port_description=text(cols[8].get(key)),
                    remote_system_name=text(cols[9].get(key)),
                    remote_system_description=text(cols[10].get(key)),
                    remote_management_ip=addresses.get(key),
                )
            )
        return neighbors
