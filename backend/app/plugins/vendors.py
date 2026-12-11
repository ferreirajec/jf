"""Vendor plugins: they reuse the generic SNMP discovery and add vendor knowledge,
for now how to read the firmware version and which device type to assume."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from app.plugins import health
from app.plugins.base import (
    HealthSensorInfo,
    NeighborInfo,
    PluginCapability,
    PluginCategory,
    PluginMetadata,
    merge_neighbors,
)
from app.plugins.registry import register_plugin
from app.plugins.snmp_generic import GenericSnmpPlugin, cdp_neighbors, text

if TYPE_CHECKING:
    from app.discovery.snmp import SnmpClient

_CAPS = (
    PluginCapability.DISCOVER_DEVICES,
    PluginCapability.DISCOVER_NEIGHBORS,
    PluginCapability.COLLECT_INVENTORY,
    PluginCapability.COLLECT_HEALTH,
)


def _meta(name: str, vendor: str, category: PluginCategory, description: str) -> PluginMetadata:
    return PluginMetadata(name, "1.0.0", vendor, category, _CAPS, description)


@register_plugin
class CiscoPlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("cisco", "Cisco", PluginCategory.NETWORK, "IOS, IOS-XE, NX-OS")
    enterprise_ids = (9,)
    # "Version 15.2(4)E10," (IOS/IOS-XE) and "Version 9.3(10)" (NX-OS)
    firmware_patterns = (r"Version\s+([\w.()\-]+)",)

    async def neighbors(self, client: SnmpClient) -> list[NeighborInfo]:
        return merge_neighbors(await self.lldp_neighbors(client), await cdp_neighbors(client))

    async def health_sensors(self, client: SnmpClient) -> list[HealthSensorInfo]:
        # CISCO-ENVMON-MIB has the vendor's own verdict for fans, supplies and
        # temperatures; newer platforms only have CISCO-ENTITY-SENSOR-MIB.
        return (
            await health.cisco_envmon(client)
            or await health.entity_sensors(
                client, health.CISCO_ENTITY_SENSOR, "cisco-entity-sensor"
            )
            or await health.entity_sensors(client)
        )


@register_plugin
class AristaPlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("arista", "Arista", PluginCategory.NETWORK, "EOS")
    enterprise_ids = (30065,)
    firmware_patterns = (r"EOS version\s+([\w.\-]+)",)
    # ARISTA-ENTITY-SENSOR-MIB aristaEntSensorThresholdEntry: 3 highWarning,
    # 4 highCritical, in the same units as the sensor value.
    THRESHOLDS = "1.3.6.1.4.1.30065.3.12.1.1.1"

    async def health_sensors(self, client: SnmpClient) -> list[HealthSensorInfo]:
        sensors = await health.entity_sensors(client)
        if not sensors:
            return sensors
        rows = health.table_rows(await client.walk(self.THRESHOLDS), self.THRESHOLDS)
        raw = health.table_rows(await client.walk(health.ENTITY_SENSOR), health.ENTITY_SENSOR)
        for sensor in sensors:
            row, value = rows.get(sensor.ent_index or -1, {}), raw.get(sensor.ent_index or -1, {})
            for col, attr in ((3, "threshold_warning"), (4, "threshold_critical")):
                limit = row.get(col)
                # Arista reports "no threshold" with very large sentinel values.
                if isinstance(limit, int) and abs(limit) < 1_000_000_000:
                    setattr(sensor, attr, health.scaled(limit, value.get(2), value.get(3)))
        return sensors


@register_plugin
class JuniperPlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("juniper", "Juniper", PluginCategory.NETWORK, "Junos")
    enterprise_ids = (2636,)
    firmware_patterns = (r"JUNOS\s+([\w.\-]+)",)


@register_plugin
class FortinetPlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("fortinet", "Fortinet", PluginCategory.NETWORK, "FortiGate")
    enterprise_ids = (12356,)
    default_device_type = "firewall"
    FG_SYS_VERSION = "1.3.6.1.4.1.12356.101.4.1.1.0"

    async def extra_firmware(self, client: SnmpClient) -> str | None:
        return text((await client.get(self.FG_SYS_VERSION)).get(self.FG_SYS_VERSION))


@register_plugin
class BrocadePlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("brocade", "Brocade", PluginCategory.STORAGE, "Fabric OS SAN")
    enterprise_ids = (1588,)
    default_device_type = "san-switch"
    SW_FIRMWARE_VERSION = "1.3.6.1.4.1.1588.2.1.1.1.1.6.0"

    async def extra_firmware(self, client: SnmpClient) -> str | None:
        oid = self.SW_FIRMWARE_VERSION
        return text((await client.get(oid)).get(oid))


@register_plugin
class NetAppPlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("netapp", "NetApp", PluginCategory.STORAGE, "ONTAP")
    enterprise_ids = (789,)
    default_device_type = "storage"
    firmware_patterns = (r"NetApp Release\s+([\w.\-]+)",)
