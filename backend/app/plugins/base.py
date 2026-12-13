from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from app.compute.base import ComputeInventory
    from app.compute.hci import HciInventory
    from app.discovery.snmp import SnmpClient
    from app.plugins.san import SanInventory
    from app.storage.base import StorageInventory


class PluginCategory(enum.StrEnum):
    NETWORK = "network"
    STORAGE = "storage"
    COMPUTE = "compute"
    GENERIC = "generic"


class PluginCapability(enum.StrEnum):
    DISCOVER_DEVICES = "discover_devices"
    DISCOVER_NEIGHBORS = "discover_neighbors"  # LLDP (and CDP on Cisco)
    COLLECT_INVENTORY = "collect_inventory"
    COLLECT_HEALTH = "collect_health"
    UPGRADE_FIRMWARE = "upgrade_firmware"


@dataclass(frozen=True)
class PluginMetadata:
    name: str
    version: str
    vendor: str
    category: PluginCategory
    capabilities: tuple[PluginCapability, ...]
    description: str = ""


@dataclass
class NeighborInfo:
    local_port: str | None
    remote_system_name: str | None
    remote_port: str | None
    remote_port_description: str | None = None
    remote_chassis_id: str | None = None
    remote_management_ip: str | None = None
    remote_system_description: str | None = None
    remote_platform: str | None = None  # CDP only, e.g. "cisco WS-C2960X-48FPD-L"
    protocol: str = "lldp"  # lldp | cdp


def merge_neighbors(lldp: list[NeighborInfo], cdp: list[NeighborInfo]) -> list[NeighborInfo]:
    """LLDP plus the CDP neighbours LLDP did not already report on the same port. When
    both see a neighbour, LLDP wins but borrows the CDP platform."""
    from app.netnames import normalize_port, short_name

    seen = {(normalize_port(n.local_port), short_name(n.remote_system_name)): n for n in lldp}
    merged = list(lldp)
    for n in cdp:
        twin = seen.get((normalize_port(n.local_port), short_name(n.remote_system_name)))
        if twin is None:
            merged.append(n)
        elif not twin.remote_platform:
            twin.remote_platform = n.remote_platform
    return merged


@dataclass
class InventoryItemInfo:
    """One physical component (ENTITY-MIB entPhysicalEntry)."""

    category: str  # chassis | stack | module | power-supply | fan | transceiver | cpu
    ent_index: int
    parent_index: int | None = None
    name: str | None = None
    description: str | None = None
    model: str | None = None
    serial_number: str | None = None
    hardware_rev: str | None = None
    firmware_rev: str | None = None
    software_rev: str | None = None
    manufacturer: str | None = None
    is_fru: bool | None = None
    port: str | None = None  # for transceivers: the port they are plugged into


@dataclass
class HealthSensorInfo:
    """One environmental reading: a temperature, a fan, a power supply..."""

    kind: str  # temperature | fan | power-supply | voltage | current | power | other
    name: str
    status: str  # ok | warning | critical | unknown | not-present
    source: str  # MIB it came from, e.g. entity-sensor, cisco-envmon
    value: float | None = None
    unit: str | None = None
    threshold_warning: float | None = None
    threshold_critical: float | None = None
    ent_index: int | None = None


@dataclass
class SwitchPortInfo:
    """Layer-2 configuration of a switch port (``show interface(s) switchport``)."""

    name: str
    mode: str | None = None  # access | trunk | routed | other
    access_vlan: int | None = None
    native_vlan: int | None = None
    allowed_vlans: str | None = None  # normalised: "10,20,100-110"; "1-4094" for ALL
    voice_vlan: int | None = None


@dataclass
class MacEntryInfo:
    """One learned MAC address in a switch's forwarding table."""

    mac: str
    port: str
    vlan: int | None = None
    static: bool = False


@dataclass
class DiscoveryResult:
    sys_name: str | None = None
    sys_description: str | None = None
    sys_object_id: str | None = None
    sys_location: str | None = None
    uptime_seconds: int | None = None
    vendor: str | None = None
    model: str | None = None
    serial_number: str | None = None
    firmware_version: str | None = None
    device_type: str | None = None
    neighbors: list[NeighborInfo] = field(default_factory=list)
    inventory: list[InventoryItemInfo] = field(default_factory=list)
    # None when health was not collected (e.g. SSH-only discovery); [] when the device
    # exposes no sensors.
    health: list[HealthSensorInfo] | None = None
    # Pools, SVMs, volumes and LUNs of a storage array (API discovery only).
    storage: StorageInventory | None = None
    # Fibre Channel switches: ports, logins, active zoning and fabrics.
    san: SanInventory | None = None
    # Clusters, hosts, VMs, datastores and networks of a virtualisation manager.
    compute: ComputeInventory | None = None
    # Hyperconverged federations (HPE SimpliVity): clusters, nodes, datastores.
    hci: HciInventory | None = None
    # Ethernet switches: switchport configuration and MAC address table (None = not read).
    switchports: list[SwitchPortInfo] | None = None
    mac_table: list[MacEntryInfo] | None = None


class SnmpDiscoveryPlugin:
    """Base class for plugins that discover devices over SNMP.

    Subclasses list the IANA enterprise numbers they handle in ``enterprise_ids``; the
    registry picks the matching vendor plugin, falling back to the generic one.
    """

    metadata: ClassVar[PluginMetadata]
    enterprise_ids: ClassVar[tuple[int, ...]] = ()

    def matches(self, sys_object_id: str | None, sys_description: str | None) -> bool:
        enterprise = enterprise_number(sys_object_id)
        return enterprise is not None and enterprise in self.enterprise_ids

    async def discover(self, client: SnmpClient) -> DiscoveryResult:
        raise NotImplementedError


ENTERPRISES_PREFIX = "1.3.6.1.4.1."


def enterprise_number(sys_object_id: str | None) -> int | None:
    if not sys_object_id or not sys_object_id.startswith(ENTERPRISES_PREFIX):
        return None
    try:
        return int(sys_object_id[len(ENTERPRISES_PREFIX) :].split(".")[0])
    except ValueError:
        return None


class SshDiscoveryPlugin:
    """Base class for plugins that read a device's CLI over SSH.

    ``platforms`` are the Netmiko device types the plugin handles (the first is the one
    used to connect); ``commands`` are run in order and their raw output handed to
    ``parse``, which needs no network and is unit-tested with recorded output.
    """

    metadata: ClassVar[PluginMetadata]
    platforms: ClassVar[tuple[str, ...]] = ()
    commands: ClassVar[tuple[str, ...]] = ()
    enterprise_ids: ClassVar[tuple[int, ...]] = ()

    # Platforms that Netmiko knows under another name (e.g. old MDS SAN-OS -> cisco_nxos).
    connect_as: ClassVar[dict[str, str]] = {}

    def device_type_for(self, platform: str) -> str:
        return self.connect_as.get(platform, platform)

    def more_commands(self, outputs: dict[str, str]) -> tuple[str, ...]:
        """Commands to run in the same session once ``commands`` have run, chosen from
        their output (e.g. the FC commands only when ``show version`` says MDS)."""
        return ()

    def parse(self, outputs: dict[str, str]) -> DiscoveryResult:
        raise NotImplementedError
