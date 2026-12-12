"""Fibre Channel SAN switches: parsers for the CLI of Brocade Fabric OS and Cisco MDS.

Only read-only commands that exist in every release are used, and the parsers go by
headers and patterns rather than fixed columns, so they read Fabric OS 5.x to 9.x and
SAN-OS 3.x / NX-OS 5.x to 9.x alike:

    Brocade: version, switchshow, chassisshow, fabricshow, islshow, nsshow, cfgshow,
             porterrshow
    MDS:     show version, show interface brief, show interface, show flogi database,
             show fcns database, show zoneset active, show topology, show fcdomain
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.plugins.base import InventoryItemInfo, NeighborInfo

WWN = r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){7}"
WWN_RE = re.compile(WWN)


def wwn(value: str | None) -> str | None:
    return value.lower() if value and WWN_RE.fullmatch(value.strip()) else None


@dataclass
class SanPortInfo:
    name: str  # "0", "3/12" (Brocade slot/port), "fc1/1" (MDS)
    index: int | None = None
    state: str | None = None  # as the switch says it: Online, No_Light, up, notConnected...
    online: bool = False
    port_type: str | None = None  # F, E, N, TE, G, L, U...
    speed: str | None = None  # "16G", "N32" -> "32G"
    wwpn: str | None = None  # the switch port's own WWN
    vsan: int | None = None
    neighbor: str | None = None  # E-ports: the switch on the other side
    port_channel: str | None = None
    detail: str | None = None  # "Disabled (Persistent)", "sfpAbsent"...
    crc_errors: int | None = None
    link_failures: int | None = None
    sync_losses: int | None = None
    signal_losses: int | None = None


@dataclass
class SanLoginInfo:
    """A device logged in to a port of this switch (fabric login / local name server)."""

    port: str | None
    wwpn: str
    wwnn: str | None = None
    fcid: str | None = None
    vsan: int | None = None
    fabric: str | None = None  # WWN of the fabric (Brocade: principal switch; MDS: per VSAN)
    kind: str = "unknown"  # initiator | target | initiator+target | unknown
    alias: str | None = None
    symbolic: str | None = None
    vendor: str | None = None
    fc4s: str | None = field(default=None, repr=False)


@dataclass
class SanZoneInfo:
    zoneset: str | None
    name: str
    vsan: int | None = None
    members: list[str] = field(default_factory=list)  # WWPNs, or "1,4" / "device-alias:x"


@dataclass
class SanFabricInfo:
    vsan: int | None
    fabric_wwn: str | None
    fabric_name: str | None = None
    principal: bool = False
    domain_id: int | None = None
    switch_wwn: str | None = None


@dataclass
class SanInventory:
    switch_wwn: str | None = None
    domain_id: int | None = None
    fabrics: list[SanFabricInfo] = field(default_factory=list)
    zoneset: str | None = None
    ports: list[SanPortInfo] = field(default_factory=list)
    logins: list[SanLoginInfo] = field(default_factory=list)
    zones: list[SanZoneInfo] = field(default_factory=list)
    neighbors: list[NeighborInfo] = field(default_factory=list)


def _count(value: str) -> int | None:
    """Counters as the switches print them: 12, 1.2k, 665k, 7.0m, 1.2g."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmg]?)", value.strip().lower())
    if not match:
        return None
    return int(float(match.group(1)) * {"": 1, "k": 1e3, "m": 1e6, "g": 1e9}[match.group(2)])


def _kind(text: str | None) -> str:
    t = (text or "").lower()
    init, target = "init" in t, "target" in t
    if init and target:
        return "initiator+target"
    return "initiator" if init else "target" if target else "unknown"


# --- Brocade Fabric OS ---------------------------------------------------------------------

# switchType (major number) -> model. Unknown types are shown as "switchType N".
BROCADE_TYPES = {
    34: "200E", 42: "48000", 46: "7500", 58: "5000", 62: "DCX", 64: "5300", 66: "5100",
    71: "300", 72: "5480", 73: "5470", 76: "8000", 77: "DCX-4S", 83: "7800", 109: "6510",
    117: "6547", 118: "6505", 120: "DCX 8510-8", 121: "DCX 8510-4", 124: "5430", 125: "5431",
    129: "6548", 130: "M6505", 133: "6520", 134: "5432", 148: "7840", 162: "G620",
    165: "X6-4", 166: "X6-8", 170: "G610", 173: "G630", 178: "7810", 179: "X7-4",
    180: "X7-8", 181: "G720", 183: "G620", 189: "G730",
}  # fmt: skip
BROCADE_STATES_ONLINE = {"online"}
PORT_TYPE = re.compile(r"^(?:[A-Z]{1,2}|EX|VE|VEX|LE)-Port$")


def brocade_version(output: str) -> str | None:
    match = re.search(r"Fabric OS:\s+(v?\S+)", output or "")
    return match.group(1) if match else None


def brocade_header(output: str) -> dict[str, str]:
    """``switchName:  sw1`` lines at the top of switchshow."""
    values = {}
    for line in (output or "").splitlines():
        match = re.match(r"^(\w[\w ]*?):\s+(.*\S)\s*$", line)
        if match and not line.startswith(" "):
            values.setdefault(match.group(1).strip(), match.group(2).strip())
    return values


def brocade_model(switch_type: str | None) -> str | None:
    if not switch_type:
        return None
    match = re.match(r"(\d+)", switch_type)
    if not match:
        return None
    number = int(match.group(1))
    # The vendor is shown next to it: "G620", not "Brocade G620".
    return BROCADE_TYPES.get(number, f"switchType {number}")


def _speed(value: str) -> str | None:
    match = re.fullmatch(r"N?(\d+(?:\.\d+)?)G?", value)
    return f"{match.group(1)}G" if match else (None if value in ("--", "AN") else value)


def brocade_ports(switchshow: str) -> list[SanPortInfo]:
    lines = (switchshow or "").splitlines()
    try:
        rule = next(i for i, line in enumerate(lines) if re.match(r"^=+\s*$", line.strip()))
    except StopIteration:
        return _brocade_ports_v5(lines)
    header = lines[rule - 1].split()
    if "State" not in header:
        return []
    state_at = header.index("State")
    ports = []
    for line in lines[rule + 1 :]:
        if not re.match(r"^\s*\d+\s", line):
            continue
        tokens = line.split()
        if len(tokens) <= state_at:
            continue
        cols = dict(zip(header[:state_at], tokens[:state_at], strict=False))
        rest = tokens[state_at:]
        state = rest.pop(0)
        if rest and rest[0] in ("FC", "VE", "FCIP", "FCoE", "VEX"):
            rest.pop(0)
        port_type = rest.pop(0) if rest and PORT_TYPE.match(rest[0]) else None
        comment = " ".join(rest)
        neighbor = None
        name_match = re.search(r'"([^"]+)"', comment)
        wwn_match = WWN_RE.search(comment)
        if port_type and port_type.startswith(("E", "EX", "VE")):
            neighbor = (
                name_match.group(1)
                if name_match
                else (wwn_match.group(0).lower() if wwn_match else None)
            )
        slot = cols.get("Slot")
        number = cols.get("Port") or cols.get("Index") or cols.get("Area") or "0"
        index_text = cols.get("Index") or cols.get("Area")
        ports.append(
            SanPortInfo(
                name=f"{slot}/{number}" if slot is not None else number,
                index=int(index_text) if index_text and index_text.isdigit() else None,
                state=state,
                online=state.lower() in BROCADE_STATES_ONLINE,
                port_type=port_type.split("-")[0] if port_type else None,
                speed=_speed(cols["Speed"]) if "Speed" in cols else None,
                neighbor=neighbor,
                detail=(comment if not port_type else None) or None,
            )
        )
    return ports


def _brocade_ports_v5(lines: list[str]) -> list[SanPortInfo]:
    """Fabric OS 5.x and earlier: ``port  0: id N2 Online   F-Port 10:00:...``."""
    ports = []
    for line in lines:
        match = re.match(r"^\s*port\s+(\d+):\s+\S+\s+(\S+)\s+(\S+)\s*(.*)$", line)
        if not match:
            continue
        rest = match.group(4).split()
        port_type = rest.pop(0) if rest and PORT_TYPE.match(rest[0]) else None
        comment = " ".join(rest)
        name_match = re.search(r'"([^"]+)"', comment)
        ports.append(
            SanPortInfo(
                name=match.group(1),
                index=int(match.group(1)),
                state=match.group(3),
                online=match.group(3).lower() in BROCADE_STATES_ONLINE,
                port_type=port_type.split("-")[0] if port_type else None,
                speed=_speed(match.group(2)),
                neighbor=name_match.group(1) if name_match and port_type == "E-Port" else None,
                detail=(comment if not port_type else None) or None,
            )
        )
    return ports


def brocade_port_errors(output: str) -> dict[str, dict[str, int | None]]:
    """porterrshow by port: crc, link failures, sync and signal losses."""
    lines = (output or "").splitlines()
    head = next((line for line in lines if "frames" in line), "")
    # Fabric OS 6.3 and later print "crc err" and "crc g_eof": the columns shift by one.
    shift = 1 if head.split().count("crc") >= 2 else 0
    out: dict[str, dict[str, int | None]] = {}
    for line in lines:
        match = re.match(r"^\s*(\d+(?:/\d+)?):\s+(.*)$", line)
        if not match:
            continue
        values = match.group(2).split()
        if len(values) < 12 + shift:
            continue
        out[match.group(1)] = {
            "crc_errors": _count(values[3]),
            "link_failures": _count(values[9 + shift]),
            "sync_losses": _count(values[10 + shift]),
            "signal_losses": _count(values[11 + shift]),
        }
    return out


def brocade_fabric(fabricshow: str, header: dict[str, str]) -> SanFabricInfo:
    principal = re.search(rf"^\s*\d+:\s+\w+\s+({WWN}).*>\s*\"?([^\"\s]*)", fabricshow or "", re.M)
    name = re.search(r"^\s*Fabric Name:\s*(\S+)", fabricshow or "", re.M)
    own = wwn(header.get("switchWwn"))
    domain = header.get("switchDomain")
    fabric_wwn = principal.group(1).lower() if principal else own
    return SanFabricInfo(
        vsan=None,
        fabric_wwn=fabric_wwn,
        fabric_name=(name.group(1) if name else header.get("Fabric Name")),
        principal=(header.get("switchRole", "").lower() == "principal") or fabric_wwn == own,
        domain_id=int(domain) if domain and domain.isdigit() else None,
        switch_wwn=own,
    )


def brocade_aliases(cfgshow: str) -> dict[str, str]:
    """WWPN -> alias, from the defined configuration of cfgshow."""
    out: dict[str, str] = {}
    current = None
    for line in (cfgshow or "").splitlines():
        if line.strip().startswith("Effective configuration"):
            break
        match = re.match(r"^\s*alias:\s*(\S+)\s*(.*)$", line)
        if match:
            current = match.group(1)
            rest = match.group(2)
        elif re.match(r"^\s*(cfg|zone):", line):
            current, rest = None, ""
        else:
            rest = line
        if current:
            for found in WWN_RE.findall(rest):
                out.setdefault(found.lower(), current)
    return out


def brocade_zones(cfgshow: str) -> tuple[str | None, list[SanZoneInfo]]:
    """The effective configuration: its name and zones (members as WWPNs or d,p)."""
    text = cfgshow or ""
    at = text.find("Effective configuration")
    if at < 0:
        return None, []
    cfg_name, zones = None, []
    zone: SanZoneInfo | None = None
    for line in text[at:].splitlines()[1:]:
        cfg = re.match(r"^\s*cfg:\s*(\S+)", line)
        if cfg:
            cfg_name = cfg.group(1)
            continue
        new = re.match(r"^\s*zone:\s*(\S+)\s*(.*)$", line)
        if new:
            zone = SanZoneInfo(zoneset=cfg_name, name=new.group(1))
            zones.append(zone)
            line = new.group(2)
        if zone is None:
            continue
        for member in re.split(r"[;\s]+", line.strip()):
            if not member:
                continue
            zone.members.append(member.lower() if WWN_RE.fullmatch(member) else member)
    return cfg_name, zones


def brocade_logins(nsshow: str, ports: list[SanPortInfo], fabric: str | None) -> list[SanLoginInfo]:
    by_index = {p.index: p.name for p in ports if p.index is not None}
    logins: list[SanLoginInfo] = []
    entry: SanLoginInfo | None = None
    for line in (nsshow or "").splitlines():
        match = re.match(
            rf"^\s*(?:N|NL|U)\s+([0-9a-fA-F]{{6}});\s*[\d,]*;\s*({WWN});\s*({WWN});", line
        )
        if match:
            entry = SanLoginInfo(
                port=None,
                fcid="0x" + match.group(1).lower(),
                wwpn=match.group(2).lower(),
                wwnn=match.group(3).lower(),
                fabric=fabric,
            )
            logins.append(entry)
            continue
        if entry is None:
            continue
        field_match = re.match(r"^\s*([A-Za-z0-9 ]+?):\s*(.*)$", line)
        if not field_match:
            continue
        key, value = field_match.group(1).strip().lower(), field_match.group(2).strip()
        if key == "port index" and value.isdigit():
            entry.port = by_index.get(int(value), value)
        elif key == "device type":
            entry.kind = _kind(value)
        elif key == "fc4s":
            entry.fc4s = value
        elif key in ("nodesymb", "portsymb"):
            symbolic = re.sub(r"^\[\d+\]\s*", "", value).strip().strip('"')
            if symbolic and (key == "nodesymb" or not entry.symbolic):
                entry.symbolic = symbolic
            if entry.vendor is None and symbolic:
                entry.vendor = vendor_from(symbolic)
    for login in logins:
        fc4s = login.fc4s or ""
        if login.kind == "unknown" and "FCP" in fc4s:
            # Before "Device type" (FOS 7) the name server shows a target's SCSI inquiry
            # data next to FCP: "FC4s: FCP [NETAPP  LUN C-Mode  9800]".
            login.kind = "target" if "[" in fc4s else "initiator"
        if login.port is None and login.fcid:
            area = int(login.fcid[-4:-2], 16)
            login.port = by_index.get(area)
    return logins


VENDORS = (
    ("emulex", "Emulex"), ("lpe", "Emulex"), ("qlogic", "QLogic"), ("qle", "QLogic"),
    ("netapp", "NetApp"), ("hpe", "HPE"), ("hp ", "HPE"), ("ibm", "IBM"), ("dell", "Dell"),
    ("emc", "Dell EMC"), ("pure", "Pure Storage"), ("hitachi", "Hitachi"), ("cisco", "Cisco"),
    ("brocade", "Brocade"), ("vmware", "VMware"), ("huawei", "Huawei"),
)  # fmt: skip


def vendor_from(symbolic: str) -> str | None:
    lowered = symbolic.lower()
    return next((name for key, name in VENDORS if lowered.startswith(key)), None) or next(
        (name for key, name in VENDORS if key.strip() in lowered.split()), None
    )


def brocade_isls(
    islshow: str, switchshow_ports: list[SanPortInfo], by_index: dict[int, str]
) -> list[NeighborInfo]:
    neighbors = []
    for line in (islshow or "").splitlines():
        match = re.match(
            rf"^\s*\d+:\s*(\d+(?:/\d+)?)\s*->\s*(\d+(?:/\d+)?)\s+({WWN})\s+(\d+)\s+(\S+)", line
        )
        if match:
            local = match.group(1)
            neighbors.append(
                NeighborInfo(
                    local_port=by_index.get(int(local), local) if local.isdigit() else local,
                    remote_system_name=match.group(5).strip('"'),
                    remote_port=match.group(2),
                    remote_chassis_id=match.group(3).lower(),
                    protocol="fc",
                )
            )
    if neighbors:
        return neighbors
    return [
        NeighborInfo(
            local_port=p.name, remote_system_name=p.neighbor, remote_port=None, protocol="fc"
        )
        for p in switchshow_ports
        if p.port_type in ("E", "EX") and p.neighbor and p.online
    ]


def brocade_chassis(output: str) -> tuple[str | None, list[InventoryItemInfo]]:
    """chassisshow: the FRUs (blades, power supplies, fans, WWN card) and the serial."""
    items: list[InventoryItemInfo] = []
    serial = None
    block: dict[str, str] = {}
    title = None

    def flush() -> None:
        nonlocal serial
        if not title:
            return
        upper = title.upper()
        category = (
            "power-supply" if "POWER" in upper
            else "fan" if "FAN" in upper
            else "chassis" if "CHASSIS" in upper or "WWN" in upper
            else "module"
        )  # fmt: skip
        sn = block.get("Factory Serial Num") or block.get("Serial Num")
        if category == "chassis" and sn and not serial:
            serial = sn
        items.append(
            InventoryItemInfo(
                category=category,
                ent_index=len(items) + 1,
                name=title,
                model=block.get("Factory Part Num") or block.get("Part Num"),
                serial_number=sn,
                manufacturer="Brocade",
                is_fru=True,
            )
        )

    for line in (output or "").splitlines():
        head = re.match(r"^([A-Z][A-Z /]+?)\s+(Slot|Unit):\s*(\d+)", line)
        if head:
            flush()
            title, block = f"{head.group(1).strip()} {head.group(2)} {head.group(3)}", {}
            continue
        match = re.match(r"^\s*([A-Za-z][A-Za-z ]+?):\s*(\S.*?)\s*$", line)
        if match and title:
            block.setdefault(match.group(1), match.group(2))
    flush()
    chassis = re.search(r"^Chassis Factory Serial Num:\s*(\S+)", output or "", re.M)
    if chassis:
        serial = chassis.group(1)
    if not serial:
        serial = next((i.serial_number for i in items if i.serial_number), None)
    return serial, items


def parse_brocade(
    outputs: dict[str, str],
) -> tuple[dict[str, str | None], SanInventory, list[InventoryItemInfo]]:
    """Returns (identity fields, SAN inventory, physical inventory)."""
    header = brocade_header(outputs.get("switchshow", ""))
    ports = brocade_ports(outputs.get("switchshow", ""))
    errors = brocade_port_errors(outputs.get("porterrshow", ""))
    by_index = {p.index: p.name for p in ports if p.index is not None}
    for p in ports:
        found = (errors.get(str(p.index)) if p.index is not None else None) or errors.get(p.name)
        if found:
            for key, value in found.items():
                setattr(p, key, value)
    fabric = brocade_fabric(outputs.get("fabricshow", ""), header)
    zoneset, zones = brocade_zones(outputs.get("cfgshow", ""))
    if not zoneset:
        cfg = re.search(r"\((\S+)\)", header.get("zoning", ""))
        zoneset = cfg.group(1) if cfg else None
    aliases = brocade_aliases(outputs.get("cfgshow", ""))
    logins = brocade_logins(outputs.get("nsshow", ""), ports, fabric.fabric_wwn)
    for login in logins:
        login.alias = aliases.get(login.wwpn)
    serial, items = brocade_chassis(outputs.get("chassisshow", ""))
    identity = {
        "sys_name": header.get("switchName"),
        "model": brocade_model(header.get("switchType")),
        "serial_number": serial,
        "firmware_version": brocade_version(outputs.get("version", "")),
    }
    inventory = SanInventory(
        switch_wwn=fabric.switch_wwn,
        domain_id=fabric.domain_id,
        fabrics=[fabric],
        zoneset=zoneset,
        ports=ports,
        logins=logins,
        zones=zones,
        neighbors=brocade_isls(outputs.get("islshow", ""), ports, by_index),
    )
    return identity, inventory, items


# --- Cisco MDS (SAN-OS / NX-OS) ------------------------------------------------------------


def is_mds(show_version: str | None) -> bool:
    text = show_version or ""
    return bool(re.search(r"\bMDS\b|SAN-OS|Storage Area Networking", text))


def mds_identity(show_version: str) -> dict[str, str | None]:
    text = show_version or ""
    version = re.search(r"^\s*(?:system|NXOS):\s+version\s+(\S+)", text, re.M | re.I)
    model = re.search(r"cisco\s+(MDS\s+\S+)", text, re.I)
    serial = re.search(r"Processor Board ID\s+(\S+)", text)
    name = re.search(r"Device name:\s*(\S+)", text) or re.search(
        r"^(?!Kernel\b|System\b)(\S+)\s+uptime is", text, re.M
    )
    return {
        "sys_name": name.group(1) if name else None,
        "model": model.group(1) if model else None,
        "serial_number": serial.group(1) if serial else None,
        "firmware_version": version.group(1) if version else None,
    }


def mds_ports(brief: str) -> list[SanPortInfo]:
    ports = []
    for line in (brief or "").splitlines():
        if not re.match(r"^(?:fc|vfc)\d+/\d+\s", line):
            continue
        t = line.split()
        if len(t) < 5:
            continue
        status = t[4]
        rest = t[5:]
        sfp = rest.pop(0) if rest else None
        mode = rest.pop(0) if rest else None
        speed = rest.pop(0) if rest and re.fullmatch(r"\d+(?:\.\d+)?|auto", rest[0]) else None
        channel = rest.pop(0) if rest else None
        ports.append(
            SanPortInfo(
                name=t[0],
                state=status,
                online=status in ("up", "trunking"),
                port_type=mode if mode and mode != "--" else None,
                speed=f"{speed}G" if speed and speed != "auto" else None,
                vsan=int(t[1]) if t[1].isdigit() else None,
                port_channel=f"port-channel{channel}" if channel and channel.isdigit() else None,
                detail=None
                if status in ("up", "trunking")
                else (status if sfp in (None, "--") else f"{status} ({sfp})"),
            )
        )
    return ports


def _number(pattern: str, text: str) -> int | None:
    match = re.search(pattern, text, re.I)
    return int(match.group(1)) if match else None


def mds_interface_details(output: str) -> dict[str, dict]:
    """``show interface``: per FC port its WWN and error counters."""
    out: dict[str, dict] = {}
    blocks = re.split(r"^(?=(?:fc|vfc)\d+/\d+ is )", output or "", flags=re.M)
    for block in blocks:
        head = re.match(r"^((?:fc|vfc)\d+/\d+) is ", block)
        if not head:
            continue

        port_wwn = re.search(rf"Port WWN is ({WWN})", block)
        out[head.group(1)] = {
            "wwpn": port_wwn.group(1).lower() if port_wwn else None,
            "crc_errors": _number(r"(\d+)\s+(?:invalid\s+)?CRC", block),
            "link_failures": _number(r"(\d+)\s+link failures?", block),
            "sync_losses": _number(r"(\d+)\s+sync loss(?:es)?", block),
            "signal_losses": _number(r"(\d+)\s+signal loss(?:es)?", block),
        }
    return out


def mds_fcns(output: str) -> dict[str, dict[str, str | None]]:
    """``show fcns database``: WWPN -> vendor, kind and alias, fabric-wide."""
    out: dict[str, dict[str, str | None]] = {}
    last = None
    for line in (output or "").splitlines():
        match = re.match(
            rf"^\s*0x[0-9a-fA-F]+\s+\S+\s+({WWN})\s*(?:\(([^)]*)\))?\s*(\S*)\s*(?:\[([^\]]+)\])?",
            line,
        )
        if match:
            last = match.group(1).lower()
            out[last] = {
                "vendor": (match.group(2) or "").strip() or None,
                "kind": _kind(match.group(3)),
                "alias": match.group(4),
            }
            continue
        alias = re.match(r"^\s+\[([^\]]+)\]\s*$", line)
        if alias and last:
            out[last]["alias"] = alias.group(1)
    return out


def mds_flogi(output: str) -> list[SanLoginInfo]:
    logins: list[SanLoginInfo] = []
    for line in (output or "").splitlines():
        match = re.match(
            rf"^\s*(\S+)\s+(\d+)\s+(0x[0-9a-fA-F]+)\s+({WWN})\s+({WWN})\s*(?:\[([^\]]+)\])?", line
        )
        if match:
            logins.append(
                SanLoginInfo(
                    port=match.group(1),
                    vsan=int(match.group(2)),
                    fcid=match.group(3).lower(),
                    wwpn=match.group(4).lower(),
                    wwnn=match.group(5).lower(),
                    alias=match.group(6),
                )
            )
            continue
        alias = re.match(r"^\s+\[([^\]]+)\]\s*$", line)
        if alias and logins and logins[-1].alias is None:
            logins[-1].alias = alias.group(1)
    return logins


def mds_zones(output: str, aliases: dict[str, str]) -> tuple[str | None, list[SanZoneInfo]]:
    """``show zoneset active``. Members by WWPN when shown, else device-alias / fcid."""
    by_alias = {v: k for k, v in aliases.items()}
    zoneset, zones = None, []
    zone: SanZoneInfo | None = None
    current_set = None
    for line in (output or "").splitlines():
        zs = re.match(r"^\s*zoneset name (\S+) vsan (\d+)", line)
        if zs:
            current_set = zs.group(1)
            zoneset = zoneset or current_set
            continue
        z = re.match(r"^\s*zone name (\S+) vsan (\d+)", line)
        if z:
            zone = SanZoneInfo(zoneset=current_set, name=z.group(1), vsan=int(z.group(2)))
            zones.append(zone)
            continue
        if zone is None or not line.strip():
            continue
        found = WWN_RE.search(line)
        if found:
            zone.members.append(found.group(0).lower())
            continue
        alias = re.search(r"device-alias\s+(\S+?)\]?\s*$", line)
        if alias:
            name = alias.group(1).rstrip("]")
            zone.members.append(by_alias.get(name, f"device-alias:{name}"))
            continue
        other = line.strip().lstrip("* ").strip()
        if other:
            zone.members.append(other)
    return zoneset, zones


def mds_topology(output: str) -> list[NeighborInfo]:
    seen: dict[tuple, NeighborInfo] = {}
    for line in (output or "").splitlines():
        match = re.match(
            r"^\s*(\S+)\s+0x[0-9a-fA-F]+\(\d+\)\s+(\S+)\s+([\d.]+)(?:\(([^)]*)\))?", line
        )
        if match:
            key = (match.group(1), match.group(2), match.group(3))
            seen.setdefault(
                key,
                NeighborInfo(
                    local_port=match.group(1),
                    remote_system_name=match.group(4) or None,
                    remote_port=match.group(2),
                    remote_management_ip=match.group(3),
                    protocol="fc",
                ),
            )
    return list(seen.values())


def mds_fcdomain(output: str) -> list[SanFabricInfo]:
    text = output or ""
    parts = re.split(r"^\s*VSAN (\d+)\s*$", text, flags=re.M)
    blocks = (
        [(None, parts[0])] if len(parts) == 1 else list(zip(parts[1::2], parts[2::2], strict=False))
    )
    out = []
    for vsan, block in blocks:
        fabric = re.search(rf"Running fabric name:\s*({WWN})", block)
        own = re.search(rf"Local switch WWN:\s*({WWN})", block)
        domain = re.search(r"Current domain ID:\s*0x[0-9a-fA-F]+\((\d+)\)", block)
        if not (fabric or own):
            continue
        out.append(
            SanFabricInfo(
                vsan=int(vsan) if vsan else None,
                fabric_wwn=fabric.group(1).lower() if fabric else None,
                principal="is the Principal Switch" in block,
                domain_id=int(domain.group(1)) if domain else None,
                switch_wwn=own.group(1).lower() if own else None,
            )
        )
    return out


def parse_mds(outputs: dict[str, str]) -> tuple[dict[str, str | None], SanInventory]:
    identity = mds_identity(outputs.get("show version", ""))
    ports = mds_ports(outputs.get("show interface brief", ""))
    details = mds_interface_details(outputs.get("show interface", ""))
    for p in ports:
        for key, value in details.get(p.name, {}).items():
            setattr(p, key, value)
    fabrics = mds_fcdomain(outputs.get("show fcdomain", ""))
    fabric_of = {f.vsan: f.fabric_wwn for f in fabrics}
    fcns = mds_fcns(outputs.get("show fcns database", ""))
    logins = mds_flogi(outputs.get("show flogi database", ""))
    for login in logins:
        known = fcns.get(login.wwpn, {})
        login.kind = known.get("kind") or "unknown"
        login.vendor = vendor_from(known.get("vendor") or "") or known.get("vendor")
        login.alias = login.alias or known.get("alias")
        login.fabric = fabric_of.get(login.vsan) or fabric_of.get(None)
    aliases = {w: v["alias"] for w, v in fcns.items() if v.get("alias")}
    aliases.update({lg.wwpn: lg.alias for lg in logins if lg.alias})
    zoneset, zones = mds_zones(outputs.get("show zoneset active", ""), aliases)
    # The VSAN with the most logins stands for the switch (VSAN 1 is often unused).
    used = {lg.vsan for lg in logins}
    first = next((f for f in fabrics if f.vsan in used), fabrics[0] if fabrics else None)
    inventory = SanInventory(
        switch_wwn=first.switch_wwn if first else None,
        domain_id=first.domain_id if first else None,
        fabrics=fabrics,
        zoneset=zoneset,
        ports=ports,
        logins=logins,
        zones=zones,
        neighbors=mds_topology(outputs.get("show topology", "")),
    )
    return identity, inventory
