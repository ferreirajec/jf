"""Vendor-neutral SNMP discovery: SNMPv2-MIB system group, ENTITY-MIB and LLDP-MIB."""

from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING, ClassVar

import structlog

from app.plugins import health
from app.plugins.base import (
    DiscoveryResult,
    HealthSensorInfo,
    InventoryItemInfo,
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

logger = structlog.get_logger("dcm.discovery")

SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"
SYS_LOCATION = "1.3.6.1.2.1.1.6.0"

ENT_PHYSICAL = "1.3.6.1.2.1.47.1.1.1.1"  # entPhysicalEntry
ENT_DESCR, ENT_CONTAINED_IN, ENT_CLASS, ENT_NAME = 2, 4, 5, 7
ENT_HARDWARE_REV, ENT_FIRMWARE_REV, ENT_SOFTWARE_REV = 8, 9, 10
ENT_SERIAL, ENT_MFG, ENT_MODEL, ENT_IS_FRU = 11, 12, 13, 16
ENT_CLASS_CHASSIS = 3
ENT_CLASS_PORT = 10
# PhysicalClass values kept in the inventory; containers, ports and sensors are skipped.
ENT_CATEGORIES = {3: "chassis", 11: "stack", 9: "module", 6: "power-supply", 7: "fan", 12: "cpu"}
TRANSCEIVER = re.compile(r"\b(Q?SFP|SFP28|SFP\+|XFP|GBIC|CFP\d?|OSFP|transceiver)", re.IGNORECASE)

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
            PluginCapability.COLLECT_HEALTH,
        ),
        description=(
            "Standard MIBs: system group, ENTITY-MIB inventory, ENTITY-SENSOR-MIB health, "
            "LLDP neighbours."
        ),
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

        result.inventory = await self.physical_inventory(client)
        chassis = next((i for i in result.inventory if i.category == "chassis"), None)
        if chassis is None and result.inventory:
            chassis = result.inventory[0]
        if chassis:
            result.model = chassis.model
            result.serial_number = chassis.serial_number
        result.firmware_version = (
            await self.extra_firmware(client)
            or self.parse_firmware(sys_descr)
            or (chassis.software_rev if chassis else None)
        )
        result.neighbors = await self.neighbors(client)
        result.health = await self.collect_health(client)
        return result

    async def collect_health(self, client: SnmpClient) -> list[HealthSensorInfo] | None:
        """Health readings, with thresholds applied. A failure here does not fail the
        discovery: it leaves health unknown."""
        from app.discovery.snmp import SnmpError

        try:
            sensors = await self.health_sensors(client)
        except SnmpError as exc:
            logger.warning("health collection failed", error=str(exc))
            return None
        for sensor in sensors:
            health.apply_thresholds(sensor)
        return sensors

    async def health_sensors(self, client: SnmpClient) -> list[HealthSensorInfo]:
        """Vendor plugins override this to read their own MIBs."""
        return await health.entity_sensors(client)

    async def physical_inventory(self, client: SnmpClient) -> list[InventoryItemInfo]:
        rows = await client.walk(ENT_PHYSICAL)
        if not rows:
            return []
        cols = {
            c: {k[0]: v for k, v in _column(rows, ENT_PHYSICAL, c).items() if len(k) == 1}
            for c in (
                ENT_DESCR,
                ENT_CONTAINED_IN,
                ENT_CLASS,
                ENT_NAME,
                ENT_HARDWARE_REV,
                ENT_FIRMWARE_REV,
                ENT_SOFTWARE_REV,
                ENT_SERIAL,
                ENT_MFG,
                ENT_MODEL,
                ENT_IS_FRU,
            )
        }
        classes, parents = cols[ENT_CLASS], cols[ENT_CONTAINED_IN]

        def port_of(index: int) -> str | None:
            """Name of the nearest port above this entity, for transceivers."""
            seen = set()
            parent = parents.get(index)
            while isinstance(parent, int) and parent and parent not in seen:
                seen.add(parent)
                if classes.get(parent) == ENT_CLASS_PORT:
                    return text(cols[ENT_NAME].get(parent)) or text(cols[ENT_DESCR].get(parent))
                parent = parents.get(parent)
            return None

        items = []
        for index in sorted(classes):
            cls = classes[index]
            if cls not in ENT_CATEGORIES:
                continue
            name, descr, model = (
                text(cols[c].get(index)) for c in (ENT_NAME, ENT_DESCR, ENT_MODEL)
            )
            category = ENT_CATEGORIES[cls]
            port = port_of(index)
            if cls == 9 and (
                port or TRANSCEIVER.search(" ".join(filter(None, (name, descr, model))))
            ):
                category = "transceiver"
            fru = cols[ENT_IS_FRU].get(index)
            parent = parents.get(index)
            items.append(
                InventoryItemInfo(
                    category=category,
                    ent_index=index,
                    parent_index=parent if isinstance(parent, int) and parent else None,
                    name=name,
                    description=descr,
                    model=model,
                    serial_number=text(cols[ENT_SERIAL].get(index)),
                    hardware_rev=text(cols[ENT_HARDWARE_REV].get(index)),
                    firmware_rev=text(cols[ENT_FIRMWARE_REV].get(index)),
                    software_rev=text(cols[ENT_SOFTWARE_REV].get(index)),
                    manufacturer=text(cols[ENT_MFG].get(index)),
                    is_fru={1: True, 2: False}.get(fru) if isinstance(fru, int) else None,
                    port=port if category == "transceiver" else None,
                )
            )
        return items

    async def neighbors(self, client: SnmpClient) -> list[NeighborInfo]:
        """Vendor plugins override this to add proprietary protocols (CDP)."""
        return await self.lldp_neighbors(client)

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


CDP_CACHE = "1.3.6.1.4.1.9.9.23.1.2.1.1"  # cdpCacheEntry, index ifIndex.deviceIndex
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
IF_DESCR = "1.3.6.1.2.1.2.2.1.2"
_CDP_SERIAL = re.compile(r"\([^)]*\)$")


async def cdp_neighbors(client: SnmpClient) -> list[NeighborInfo]:
    """CISCO-CDP-MIB cache. Local ports come from IF-MIB ifName (or ifDescr)."""
    rows = await client.walk(CDP_CACHE)
    if not rows:
        return []
    cols = {c: _column(rows, CDP_CACHE, c) for c in (3, 4, 5, 6, 7, 8)}
    keys = sorted(cols[6].keys() | cols[7].keys())
    if_indexes = sorted({k[0] for k in keys})
    names = await client.get(*(f"{IF_NAME}.{i}" for i in if_indexes))
    missing = [i for i in if_indexes if not text(names.get(f"{IF_NAME}.{i}"))]
    descrs = await client.get(*(f"{IF_DESCR}.{i}" for i in missing)) if missing else {}

    neighbors = []
    for key in keys:
        address = cols[4].get(key)
        ip = None
        if cols[3].get(key) == 1 and isinstance(address, bytes) and len(address) == 4:
            ip = str(ipaddress.IPv4Address(address))
        device_id = text(cols[6].get(key))
        if_index = key[0]
        neighbors.append(
            NeighborInfo(
                local_port=text(names.get(f"{IF_NAME}.{if_index}"))
                or text(descrs.get(f"{IF_DESCR}.{if_index}")),
                remote_system_name=_CDP_SERIAL.sub("", device_id).strip() if device_id else None,
                remote_port=text(cols[7].get(key)),
                remote_management_ip=ip,
                remote_system_description=text(cols[5].get(key)),
                remote_platform=text(cols[8].get(key)),
                protocol="cdp",
            )
        )
    return neighbors
