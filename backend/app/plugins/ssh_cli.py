"""SSH/CLI plugins: run a few ``show`` commands and parse them with the community
TextFSM templates (ntc-templates)."""

from __future__ import annotations

import re
from typing import ClassVar

from ntc_templates.parse import parse_output

from app.plugins.base import (
    DiscoveryResult,
    InventoryItemInfo,
    NeighborInfo,
    PluginCapability,
    PluginCategory,
    PluginMetadata,
    SshDiscoveryPlugin,
    merge_neighbors,
)
from app.plugins.registry import register_plugin
from app.plugins.san import is_mds, mds_identity, parse_brocade, parse_mds
from app.plugins.snmp_generic import TRANSCEIVER
from app.plugins.switchport import parse_mac_table, parse_switchports

SHOW_VERSION = "show version"
SHOW_INVENTORY = "show inventory"
SHOW_LLDP = "show lldp neighbors detail"
SHOW_CDP = "show cdp neighbors detail"
SHOW_SWITCHPORT = "show interfaces switchport"
SHOW_MAC = "show mac address-table"

_CAPS = (
    PluginCapability.DISCOVER_DEVICES,
    PluginCapability.DISCOVER_NEIGHBORS,
    PluginCapability.COLLECT_INVENTORY,
)
_UNITS = {"year": 31_536_000, "week": 604_800, "day": 86_400, "hour": 3_600, "minute": 60}
_UNIT_RE = re.compile(r"(\d+)\s*(year|week|day|hour|minute|second)", re.IGNORECASE)
INTERFACE_NAME = re.compile(
    r"^(Ethernet|Eth|TenGigabitEthernet|Te|TwentyFiveGigE|Twe|FortyGigabitEthernet|Fo|"
    r"HundredGigE|Hu|GigabitEthernet|Gi)\d",
    re.IGNORECASE,
)


def uptime_seconds(text: str | None) -> int | None:
    """``12 weeks, 3 days, 4 hours, 25 minutes`` -> seconds."""
    if not text:
        return None
    parts = _UNIT_RE.findall(text)
    if not parts:
        return None
    return sum(int(n) * _UNITS.get(unit.lower(), 1) for n, unit in parts)


def _clean(value: object) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if value is None:
        return None
    value = str(value).strip().strip('"')
    return None if value in ("", "N/A", "n/a") else value


def _parse(platform: str, command: str, output: str | None, tolerant: bool = False) -> list[dict]:
    if not output or not output.strip():
        return []
    try:
        return parse_output(platform=platform, command=command, data=output)
    except Exception:
        # Older releases print some commands differently; the SAN switches have regex
        # fallbacks, so an unreadable table is skipped rather than failing discovery.
        if tolerant:
            return []
        raise


def classify(name: str | None, descr: str | None, pid: str | None) -> str:
    """Inventory category from the free-text fields of ``show inventory``."""
    words = " ".join(filter(None, (name, descr, pid)))
    lowered = words.lower()
    if re.search(r"power supply|\bpwr-|\bpsu\b|-pac-|-pdc-", lowered):
        return "power-supply"
    if re.search(r"\bfan\b|-fan-|fan module|fan tray", lowered):
        return "fan"
    if (name and INTERFACE_NAME.match(name)) or TRANSCEIVER.search(words):
        return "transceiver"
    if re.search(r"chassis|\bstack\b|^switch \d+$", (name or "").lower()):
        return "chassis"
    return "module"


class CliPlugin(SshDiscoveryPlugin):
    commands = (SHOW_VERSION, SHOW_INVENTORY, SHOW_LLDP)
    vendor: ClassVar[str] = ""
    # How this CLI spells it: "show interface switchport" on NX-OS.
    switchport_command: ClassVar[str] = SHOW_SWITCHPORT

    @property
    def template_platform(self) -> str:
        return self.platforms[0]

    def parse(self, outputs: dict[str, str]) -> DiscoveryResult:
        platform = self.template_platform
        version = _parse(platform, SHOW_VERSION, outputs.get(SHOW_VERSION))
        result = self.parse_version(version[0] if version else {})
        result.vendor = self.vendor
        result.inventory = self.parse_inventory(
            _parse(platform, SHOW_INVENTORY, outputs.get(SHOW_INVENTORY))
        )
        chassis = next((i for i in result.inventory if i.category == "chassis"), None)
        if chassis:
            result.model = result.model or chassis.model
            result.serial_number = result.serial_number or chassis.serial_number
        lldp = [self.neighbor(row) for row in _parse(platform, SHOW_LLDP, outputs.get(SHOW_LLDP))]
        cdp = (
            [self.cdp_neighbor(row) for row in _parse(platform, SHOW_CDP, outputs.get(SHOW_CDP))]
            if SHOW_CDP in self.commands
            else []
        )
        result.neighbors = merge_neighbors(lldp, cdp)
        self.parse_layer2(outputs, result)
        return result

    def parse_layer2(self, outputs: dict[str, str], result: DiscoveryResult) -> None:
        """Switchport configuration and MAC table; left as None (not read) when the
        switch did not answer them, so an older release keeps what was stored."""
        if outputs.get(self.switchport_command):
            result.switchports = parse_switchports(outputs[self.switchport_command])
        if outputs.get(SHOW_MAC):
            result.mac_table = parse_mac_table(self.template_platform, outputs[SHOW_MAC])

    def cdp_neighbor(self, row: dict) -> NeighborInfo:
        name = _clean(row.get("neighbor_name"))
        return NeighborInfo(
            local_port=_clean(row.get("local_interface")),
            # NX-OS reports "name(serial)"
            remote_system_name=re.sub(r"\([^)]*\)$", "", name).strip() if name else None,
            remote_port=_clean(row.get("neighbor_interface")),
            remote_management_ip=_clean(row.get("mgmt_address")),
            remote_system_description=_clean(row.get("neighbor_description")),
            remote_platform=_clean(row.get("platform")),
            protocol="cdp",
        )

    def parse_version(self, row: dict) -> DiscoveryResult:
        raise NotImplementedError

    def parse_inventory(self, rows: list[dict]) -> list[InventoryItemInfo]:
        items = []
        for number, row in enumerate(rows, start=1):
            name, descr, pid = (
                _clean(row.get("name")),
                _clean(row.get("descr")),
                _clean(row.get("pid")),
            )
            category = classify(name, descr, pid)
            items.append(
                InventoryItemInfo(
                    category=category,
                    ent_index=number,
                    name=name,
                    description=descr,
                    model=pid,
                    serial_number=_clean(row.get("sn")),
                    hardware_rev=_clean(row.get("vid")),
                    port=name if category == "transceiver" else None,
                )
            )
        # Catalyst stacks list "c93xx Stack" and then one "Switch N" per member.
        for item in items:
            if item.category == "chassis" and "stack" in (item.name or "").lower():
                item.category = "stack"
        return items

    def neighbor(self, row: dict) -> NeighborInfo:
        return NeighborInfo(
            local_port=_clean(row.get("local_interface")),
            remote_system_name=_clean(row.get("neighbor_name")),
            remote_port=_clean(row.get("neighbor_interface")),
            remote_chassis_id=_clean(row.get("chassis_id")),
            remote_management_ip=_clean(row.get("mgmt_address")),
            remote_system_description=_clean(row.get("neighbor_description")),
        )


def _meta(name: str, vendor: str, description: str) -> PluginMetadata:
    return PluginMetadata(name, "1.0.0", vendor, PluginCategory.NETWORK, _CAPS, description)


@register_plugin
class CiscoIosSsh(CliPlugin):
    metadata: ClassVar = _meta("ssh_cisco_ios", "Cisco", "IOS and IOS-XE over SSH")
    platforms = ("cisco_ios", "cisco_xe")
    vendor = "Cisco"
    commands = (*CliPlugin.commands, SHOW_CDP, SHOW_SWITCHPORT, SHOW_MAC)

    def parse_version(self, row: dict) -> DiscoveryResult:
        return DiscoveryResult(
            sys_name=_clean(row.get("hostname")),
            firmware_version=_clean(row.get("version")),
            model=_clean(row.get("hardware")),
            serial_number=_clean(row.get("serial")),
            uptime_seconds=uptime_seconds(row.get("uptime")),
        )

    def neighbor(self, row: dict) -> NeighborInfo:
        # In this template NEIGHBOR_INTERFACE is the port description.
        n = super().neighbor(row)
        n.remote_port = _clean(row.get("neighbor_port_id"))
        n.remote_port_description = _clean(row.get("neighbor_interface"))
        return n


@register_plugin
class CiscoNxosSsh(CliPlugin):
    """Nexus and MDS. On an MDS (NX-OS or the older SAN-OS) the Fibre Channel commands are
    also run; ``cisco_mds`` is for SAN-OS switches that SSHDetect does not recognise."""

    metadata: ClassVar = _meta("ssh_cisco_nxos", "Cisco", "NX-OS and MDS (SAN-OS) over SSH")
    platforms = ("cisco_nxos", "cisco_mds")
    connect_as: ClassVar = {"cisco_mds": "cisco_nxos"}
    vendor = "Cisco"
    commands = (*CliPlugin.commands, SHOW_CDP)
    switchport_command = "show interface switchport"
    # Nexus only: an MDS has no Ethernet switching to read.
    lan_commands = ("show interface switchport", SHOW_MAC)
    mds_commands = (
        "show interface brief",
        "show interface",
        "show flogi database",
        "show fcns database",
        "show zoneset active",
        "show topology",
        "show fcdomain",
    )

    def more_commands(self, outputs: dict[str, str]) -> tuple[str, ...]:
        return self.mds_commands if is_mds(outputs.get(SHOW_VERSION)) else self.lan_commands

    def parse(self, outputs: dict[str, str]) -> DiscoveryResult:
        if not is_mds(outputs.get(SHOW_VERSION)):
            return super().parse(outputs)
        platform = self.template_platform
        version = _parse(platform, SHOW_VERSION, outputs.get(SHOW_VERSION), tolerant=True)
        result = self.parse_version(version[0] if version else {})
        ident, san = parse_mds(outputs)
        for key, value in ident.items():
            if value and not getattr(result, key):
                setattr(result, key, value)
        if result.uptime_seconds is None:
            up = re.search(r"uptime is (.*)", outputs.get(SHOW_VERSION, ""))
            result.uptime_seconds = uptime_seconds(up.group(1)) if up else None
        result.vendor = self.vendor
        result.device_type = "san-switch"
        result.inventory = self.parse_inventory(
            _parse(platform, SHOW_INVENTORY, outputs.get(SHOW_INVENTORY), tolerant=True)
        )
        chassis = next((i for i in result.inventory if i.category == "chassis"), None)
        if chassis:
            result.model = result.model or chassis.model
            result.serial_number = result.serial_number or chassis.serial_number
        if result.model and not result.model.upper().startswith("MDS"):
            result.model = mds_identity(outputs.get(SHOW_VERSION, "")).get("model") or result.model
        cdp = [
            self.cdp_neighbor(row)
            for row in _parse(platform, SHOW_CDP, outputs.get(SHOW_CDP), tolerant=True)
        ]
        result.neighbors = merge_neighbors(san.neighbors, cdp)
        result.san = san
        return result

    def parse_version(self, row: dict) -> DiscoveryResult:
        return DiscoveryResult(
            sys_name=_clean(row.get("hostname")),
            firmware_version=_clean(row.get("os")),
            serial_number=_clean(row.get("serial")),
            uptime_seconds=uptime_seconds(row.get("uptime")),
        )


@register_plugin
class BrocadeFosSsh(SshDiscoveryPlugin):
    """Brocade / Broadcom Fabric OS switches and directors (FOS 5.x to 9.x)."""

    metadata: ClassVar = PluginMetadata(
        "ssh_brocade_fos",
        "1.0.0",
        "Brocade",
        PluginCategory.NETWORK,
        _CAPS,
        "Brocade Fabric OS over SSH: ports, name server, zoning, ISLs",
    )
    platforms = ("brocade_fos",)
    commands = (
        "version",
        "switchshow",
        "chassisshow",
        "fabricshow",
        "islshow",
        "nsshow",
        "cfgshow",
        "porterrshow",
        "uptime",
    )

    def parse(self, outputs: dict[str, str]) -> DiscoveryResult:
        ident, san, items = parse_brocade(outputs)
        if not ident.get("sys_name") and not san.ports:
            raise ValueError("switchshow gave no switch name and no ports")
        uptime = re.search(r"up\s+(.*?),\s+\d+\s+users?", outputs.get("uptime", ""))
        return DiscoveryResult(
            vendor="Brocade",
            device_type="san-switch",
            uptime_seconds=_brocade_uptime(uptime.group(1)) if uptime else None,
            inventory=items,
            neighbors=san.neighbors,
            san=san,
            **ident,
        )


def _brocade_uptime(text: str) -> int | None:
    """``12 days,  3:04`` / ``3:04`` / ``45 min``."""
    seconds = uptime_seconds(text) or 0
    clock = re.search(r"(\d+):(\d+)\s*$", text)
    if clock:
        seconds += int(clock.group(1)) * 3600 + int(clock.group(2)) * 60
    minutes = re.search(r"(\d+)\s+min", text)
    if minutes and not clock:
        seconds += int(minutes.group(1)) * 60
    return seconds or None


@register_plugin
class AristaEosSsh(CliPlugin):
    metadata: ClassVar = _meta("ssh_arista_eos", "Arista", "EOS over SSH")
    platforms = ("arista_eos",)
    vendor = "Arista"
    commands = (*CliPlugin.commands, "show hostname", SHOW_SWITCHPORT, SHOW_MAC)

    def parse(self, outputs: dict[str, str]) -> DiscoveryResult:
        result = super().parse(outputs)
        # "show version" on EOS has no hostname: "Hostname: leaf1\nFQDN: leaf1.example.net"
        match = re.search(r"^FQDN:\s*(\S+)", outputs.get("show hostname") or "", re.MULTILINE)
        match = match or re.search(r"^Hostname:\s*(\S+)", outputs.get("show hostname") or "", re.M)
        result.sys_name = match.group(1) if match else None
        return result

    def parse_version(self, row: dict) -> DiscoveryResult:
        return DiscoveryResult(
            firmware_version=_clean(row.get("image")),
            model=_clean(row.get("model")),
            serial_number=_clean(row.get("serial_number")),
            uptime_seconds=uptime_seconds(row.get("uptime")),
        )

    def parse_inventory(self, rows: list[dict]) -> list[InventoryItemInfo]:
        # The EOS template flattens every section; tell them apart by model/port.
        items: list[InventoryItemInfo] = []
        for row in rows:
            pid, port = _clean(row.get("pid")), _clean(row.get("port"))
            if not pid:
                continue  # port-count rows ("Management 1", "Switched 56")
            if not items:
                category, name = "chassis", None
            elif pid.upper().startswith("PWR"):
                category, name = "power-supply", f"PowerSupply{port}"
            elif pid.upper().startswith("FAN"):
                category, name = "fan", f"Fan{port}"
            else:
                category, name = "transceiver", f"Ethernet{port}"
            items.append(
                InventoryItemInfo(
                    category=category,
                    ent_index=len(items) + 1,
                    name=name,
                    description=_clean(row.get("descr")) if category == "chassis" else None,
                    model=pid,
                    serial_number=_clean(row.get("sn")),
                    hardware_rev=_clean(row.get("vid")),
                    manufacturer=_clean(row.get("descr")) if category == "transceiver" else None,
                    port=name if category == "transceiver" else None,
                )
            )
        return items
