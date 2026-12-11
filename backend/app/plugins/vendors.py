"""Vendor plugins: they reuse the generic SNMP discovery and add vendor knowledge,
for now how to read the firmware version and which device type to assume."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from app.plugins.base import PluginCapability, PluginCategory, PluginMetadata
from app.plugins.registry import register_plugin
from app.plugins.snmp_generic import GenericSnmpPlugin, text

if TYPE_CHECKING:
    from app.discovery.snmp import SnmpClient

_CAPS = (
    PluginCapability.DISCOVER_DEVICES,
    PluginCapability.DISCOVER_NEIGHBORS,
    PluginCapability.COLLECT_INVENTORY,
)


def _meta(name: str, vendor: str, category: PluginCategory, description: str) -> PluginMetadata:
    return PluginMetadata(name, "1.0.0", vendor, category, _CAPS, description)


@register_plugin
class CiscoPlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("cisco", "Cisco", PluginCategory.NETWORK, "IOS, IOS-XE, NX-OS")
    enterprise_ids = (9,)
    # "Version 15.2(4)E10," (IOS/IOS-XE) and "Version 9.3(10)" (NX-OS)
    firmware_patterns = (r"Version\s+([\w.()\-]+)",)


@register_plugin
class AristaPlugin(GenericSnmpPlugin):
    metadata: ClassVar = _meta("arista", "Arista", PluginCategory.NETWORK, "EOS")
    enterprise_ids = (30065,)
    firmware_patterns = (r"EOS version\s+([\w.\-]+)",)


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
