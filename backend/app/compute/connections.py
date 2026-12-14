"""How the compute estate is wired: each hypervisor host NIC to its switch port, each FC
HBA to the SAN switch port it logged in to, each datastore to the storage volume or LUN
behind it, and each host to the physical server in the inventory.

Everything comes from what discovery already stored: the hypervisor's own CDP/LLDP view
of its NICs, the switches' LLDP/CDP neighbour tables, the SAN switches' name server and
the storage arrays' volumes and LUNs. Nothing here talks to a device.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.compute.base import netapp_naa, norm_mac, norm_naa, scsi_key
from app.models import (
    ComputeDatastore,
    ComputeHost,
    Device,
    DeviceNeighbor,
    DeviceType,
    MacEntry,
    SanLogin,
    StorageLun,
    StorageSvm,
    StorageVolume,
    SwitchPort,
)
from app.netnames import normalize_port, short_name
from app.vlans import port_issues


@dataclass
class Connection:
    kind: str  # network | san | iscsi | storage
    manager_id: int  # the vCenter / Hyper-V / VME device it was discovered through
    source: str  # host or datastore name
    source_port: str | None  # vmnic0, vmhba2, or the datastore kind
    source_detail: str | None  # MAC, WWPN, export or LUN id
    target_device_id: int | None = None
    target_name: str | None = None  # switch, SAN switch or storage array (or what it says)
    target_port: str | None = None  # switch port, or volume / LUN
    target_detail: str | None = None  # fabric, SVM, VLAN...
    # How it was found: hypervisor-cdp, hypervisor-lldp, switch-lldp, switch-cdp,
    # fc-login, nfs-export, lun-id; "" when nothing matched.
    via: list[str] = field(default_factory=list)
    status: str = "matched"  # matched | unmatched | ambiguous | down
    vlans: list[str] = field(default_factory=list)  # what the host NIC carries
    roles: list[str] = field(default_factory=list)  # management, vmotion, iscsi, vm...
    # The switch port's layer-2 configuration (mode, access / native / allowed VLANs), when
    # the switch was discovered over SSH, and what disagrees with the VLANs the host uses.
    switch_port: dict | None = None
    issues: list[str] = field(default_factory=list)


class _Devices:
    def __init__(self, devices: list[Device]):
        self.by_id = {d.id: d for d in devices}
        self.by_name: dict[str, Device] = {}
        self.by_ip: dict[str, Device] = {}
        self.by_serial: dict[str, Device] = {}
        for d in sorted(devices, key=lambda d: d.id):
            for name in (d.hostname, d.sys_name):
                key = short_name(name)
                if key:
                    self.by_name.setdefault(key, d)
            self.by_ip.setdefault(d.management_ip, d)
            if d.serial_number:
                self.by_serial.setdefault(d.serial_number.strip().lower(), d)

    def match(self, name: str | None, address: str | None) -> Device | None:
        return self.by_name.get(short_name(name) or "") or self.by_ip.get(address or "")


async def build(
    db: AsyncSession, manager_id: int | None = None, kind: str | None = None
) -> list[Connection]:
    devices = _Devices(list(await db.scalars(select(Device))))
    hosts_q = select(ComputeHost).order_by(ComputeHost.name)
    stores_q = select(ComputeDatastore).order_by(ComputeDatastore.name)
    if manager_id is not None:
        hosts_q = hosts_q.where(ComputeHost.device_id == manager_id)
        stores_q = stores_q.where(ComputeDatastore.device_id == manager_id)
    out: list[Connection] = []
    if kind in (None, "network", "san", "iscsi"):
        hosts = list(await db.scalars(hosts_q))
        if kind in (None, "network"):
            out += await _network(db, hosts, devices)
        if kind in (None, "san"):
            out += await _san(db, hosts, devices)
        if kind in (None, "iscsi"):
            out += await _iscsi(db, hosts, devices)
    if kind in (None, "storage"):
        out += await _storage(db, list(await db.scalars(stores_q)), devices)
    return out


# --- host NIC <-> switch port -----------------------------------------------------------


async def _network(db: AsyncSession, hosts: list[ComputeHost], devices: _Devices):
    # What the switches report: their LLDP/CDP neighbours, indexed by the host's name and
    # port, and by MAC (LLDP chassis/port ids are often the NIC's MAC).
    rows = list(await db.scalars(select(DeviceNeighbor)))
    by_name_port: dict[tuple[str, str], DeviceNeighbor] = {}
    by_mac: dict[str, DeviceNeighbor] = {}
    for n in rows:
        name = short_name(n.remote_system_name)
        if name and n.remote_port:
            by_name_port.setdefault((name, n.remote_port.strip().lower()), n)
        for value in (n.remote_port, n.remote_chassis_id):
            mac = norm_mac(value)
            if mac:
                by_mac.setdefault(mac, n)

    ports = {(p.device_id, normalize_port(p.name)): p for p in await db.scalars(select(SwitchPort))}
    macs = _MacTable(list(await db.scalars(select(MacEntry))), rows, devices)

    out = []
    taken: set[tuple] = set()  # (host, switch, port) given to a NIC through the MAC table
    for host in hosts:
        names = {short_name(host.name)}
        for nic in host.nics or ():
            conn = Connection(
                kind="network",
                manager_id=host.device_id,
                source=host.name,
                source_port=nic.get("name"),
                source_detail=nic.get("mac"),
                vlans=list(nic.get("vlans") or ()),
                roles=list(nic.get("roles") or ()),
            )
            peer = nic.get("peer")
            if peer:
                target = devices.match(peer.get("system"), peer.get("address"))
                conn.target_device_id = target.id if target else None
                conn.target_name = target.hostname if target else peer.get("system")
                conn.target_port = peer.get("port")
                vlan = peer.get("vlan")
                conn.target_detail = f"VLAN {vlan}" if vlan else None
                conn.via.append(f"hypervisor-{peer.get('protocol')}")
            seen = None
            nic_name = (nic.get("name") or "").lower()
            for name in names:
                seen = seen or by_name_port.get((name or "", nic_name))
            seen = seen or by_mac.get(nic.get("mac") or "")
            if seen is not None:
                switch = devices.by_id.get(seen.device_id)
                if conn.target_device_id is None and conn.target_port is None:
                    conn.target_device_id = seen.device_id
                    conn.target_name = switch.hostname if switch else None
                    conn.target_port = seen.local_port
                    conn.via.append(f"switch-{seen.protocol}")
                elif conn.target_device_id in (None, seen.device_id) and normalize_port(
                    conn.target_port
                ) == normalize_port(seen.local_port):
                    conn.target_device_id = seen.device_id
                    conn.target_name = switch.hostname if switch else conn.target_name
                    conn.via.append(f"switch-{seen.protocol}")
            if not conn.via and nic.get("link_up") is not False:
                found = macs.find(nic.get("mac"))
                # Bonded NICs share one MAC: a port-channel holds them all; a single port
                # (active-backup) only the first of them.
                if found is not None and (
                    (normalize_port(found.port) or "").startswith("port-channel")
                    or (host.id, found.device_id, found.port) not in taken
                ):
                    taken.add((host.id, found.device_id, found.port))
                    conn.target_device_id = found.device_id
                    switch = devices.by_id.get(found.device_id)
                    conn.target_name = switch.hostname if switch else None
                    conn.target_port = found.port
                    conn.via.append("mac-table")
            if not conn.via:
                conn.status = "down" if nic.get("link_up") is False else "unmatched"
            _check_port(conn, ports)
            out.append(conn)
    return out


def _check_port(conn: Connection, ports: dict) -> None:
    """The switch port's VLAN configuration against the VLANs the host NIC uses."""
    if conn.target_device_id is None or not conn.target_port:
        return
    port = ports.get((conn.target_device_id, normalize_port(conn.target_port)))
    if port is None:
        return
    conn.switch_port = {
        "name": port.name,
        "mode": port.mode,
        "access_vlan": port.access_vlan,
        "native_vlan": port.native_vlan,
        "allowed_vlans": port.allowed_vlans,
    }
    conn.issues = port_issues(
        conn.vlans, port.mode, port.access_vlan, port.native_vlan, port.allowed_vlans
    )


class _MacTable:
    """Where the switches learned a MAC: the fallback for NICs that neither the host nor
    the switch reports over CDP/LLDP. A MAC is learned on every switch on the way, so
    ports facing another switch (an LLDP/CDP neighbour that is a known device) are left
    out, and of the rest the port with the fewest MACs is the edge port the NIC is on."""

    def __init__(self, entries: list[MacEntry], neighbors: list[DeviceNeighbor], devices):
        uplinks = {
            (n.device_id, normalize_port(n.local_port))
            for n in neighbors
            if n.remote_device_id is not None
            and getattr(devices.by_id.get(n.remote_device_id), "device_type", None)
            in (DeviceType.SWITCH, DeviceType.ROUTER, DeviceType.FIREWALL)
        }
        self.count: dict[tuple[int, str | None], int] = {}
        self.by_mac: dict[str, list[MacEntry]] = {}
        for e in entries:
            key = (e.device_id, normalize_port(e.port))
            if key in uplinks or (key[1] or "").startswith("vlan"):
                continue
            self.count[key] = self.count.get(key, 0) + 1
            self.by_mac.setdefault(e.mac, []).append(e)

    def find(self, mac: str | None) -> MacEntry | None:
        found = self.by_mac.get(norm_mac(mac) or "")
        if not found:
            return None
        return min(
            found,
            key=lambda e: (self.count[(e.device_id, normalize_port(e.port))], e.device_id),
        )


# --- FC HBA <-> SAN switch port ---------------------------------------------------------


async def _san(db: AsyncSession, hosts: list[ComputeHost], devices: _Devices):
    wwpns = [h["wwpn"] for host in hosts for h in host.hbas or () if h.get("wwpn")]
    logins: dict[str, list[SanLogin]] = {}
    if wwpns:
        for login in await db.scalars(select(SanLogin).where(SanLogin.wwpn.in_(wwpns))):
            logins.setdefault(login.wwpn, []).append(login)
    out = []
    for host in hosts:
        for hba in host.hbas or ():
            if hba.get("kind") not in ("fc", "fcoe"):
                continue
            wwpn = hba.get("wwpn")
            found = logins.get(wwpn or "", [])
            if not found:
                out.append(
                    Connection(
                        kind="san",
                        manager_id=host.device_id,
                        source=host.name,
                        source_port=hba.get("name"),
                        source_detail=wwpn,
                        status="down"
                        if hba.get("status") in ("offline", "linkdown")
                        else "unmatched",
                    )
                )
            for login in found:
                switch = devices.by_id.get(login.device_id)
                fabric = login.fabric or (f"VSAN {login.vsan}" if login.vsan else None)
                out.append(
                    Connection(
                        kind="san",
                        manager_id=host.device_id,
                        source=host.name,
                        source_port=hba.get("name"),
                        source_detail=wwpn,
                        target_device_id=login.device_id,
                        target_name=switch.hostname if switch else None,
                        target_port=login.port,
                        target_detail=fabric,
                        via=["fc-login"],
                    )
                )
    return out


# --- iSCSI adapter <-> array target (LIF) ------------------------------------------------


async def _iscsi(db: AsyncSession, hosts: list[ComputeHost], devices: _Devices):
    """Each iSCSI target address a host adapter is configured with, to the array and the
    logical interface (and SVM) that answers on it."""
    lifs: dict[str, tuple[StorageSvm, dict]] = {}
    for svm in await db.scalars(select(StorageSvm)):
        for lif in svm.interfaces or ():
            if lif.get("kind") == "ip" and lif.get("address"):
                lifs.setdefault(lif["address"], (svm, lif))
    out = []
    for host in hosts:
        for hba in host.hbas or ():
            if hba.get("kind") != "iscsi":
                continue
            for target in hba.get("targets") or ():
                address = target.rsplit(":", 1)[0]
                conn = Connection(
                    kind="iscsi",
                    manager_id=host.device_id,
                    source=host.name,
                    source_port=hba.get("name"),
                    source_detail=target,
                    roles=list(hba.get("bound_nics") or ()),
                )
                found = lifs.get(address)
                if found is None:
                    array = devices.by_ip.get(address)
                    if array is not None:
                        conn.target_device_id = array.id
                        conn.target_name = array.hostname
                        conn.via.append("iscsi-target")
                    else:
                        conn.status = "unmatched"
                else:
                    svm, lif = found
                    array = devices.by_id.get(svm.device_id)
                    conn.target_device_id = svm.device_id
                    conn.target_name = array.hostname if array else None
                    conn.target_port = lif.get("name")
                    conn.target_detail = svm.name
                    conn.via.append("iscsi-target")
                    if lif.get("state") == "down":
                        conn.status = "down"
                out.append(conn)
    return out


# --- datastore <-> storage volume / LUN -------------------------------------------------


async def _storage(db: AsyncSession, stores: list[ComputeDatastore], devices: _Devices):
    volumes: dict[str, list[StorageVolume]] = {}
    for v in await db.scalars(select(StorageVolume).where(StorageVolume.nas_path.is_not(None))):
        volumes.setdefault(v.nas_path.rstrip("/") or "/", []).append(v)
    luns: dict[str, StorageLun] = {}
    for lun in await db.scalars(
        select(StorageLun).where(
            or_(StorageLun.serial_number.is_not(None), StorageLun.naa.is_not(None))
        )
    ):
        naa = scsi_key(norm_naa(lun.naa) or netapp_naa(lun.serial_number))
        if naa:
            luns[naa] = lun

    out = []
    for ds in stores:
        if ds.remote_path:
            out.append(_nfs(ds, volumes, devices))
        for device_id in ds.devices or ():
            lun = luns.get(scsi_key(norm_naa(device_id)) or "")
            conn = Connection(
                kind="storage",
                manager_id=ds.device_id,
                source=ds.name,
                source_port=ds.kind,
                source_detail=device_id,
            )
            if lun is None:
                conn.status = "unmatched"
            else:
                array = devices.by_id.get(lun.device_id)
                conn.target_device_id = lun.device_id
                conn.target_name = array.hostname if array else None
                conn.target_port = lun.name
                conn.target_detail = lun.svm
                conn.via.append("lun-id")
            out.append(conn)
    return out


def _nfs(ds: ComputeDatastore, volumes: dict, devices: _Devices) -> Connection:
    conn = Connection(
        kind="storage",
        manager_id=ds.device_id,
        source=ds.name,
        source_port=ds.kind,
        source_detail=f"{ds.remote_host}:{ds.remote_path}",
    )
    candidates = volumes.get(ds.remote_path.rstrip("/") or "/", [])
    if len(candidates) > 1:
        # The same junction path on several SVMs or arrays: the export's host decides when
        # it is the array's address or name.
        array = devices.match(ds.remote_host, ds.remote_host)
        narrowed = [v for v in candidates if array is not None and v.device_id == array.id]
        candidates = narrowed or candidates
    if not candidates:
        conn.status = "unmatched"
        return conn
    if len(candidates) > 1:
        conn.status = "ambiguous"
        conn.target_port = ", ".join(sorted(f"{v.svm}:{v.name}" for v in candidates))
        return conn
    volume = candidates[0]
    array = devices.by_id.get(volume.device_id)
    conn.target_device_id = volume.device_id
    conn.target_name = array.hostname if array else None
    conn.target_port = volume.name
    conn.target_detail = volume.svm
    conn.via.append("nfs-export")
    return conn


# --- host <-> physical server -----------------------------------------------------------


async def servers_for_hosts(db: AsyncSession, hosts: list[ComputeHost]) -> dict[int, int]:
    """ComputeHost id -> id of the server device with the same serial number (or name)."""
    servers = list(await db.scalars(select(Device).where(Device.device_type == DeviceType.SERVER)))
    index = _Devices(servers)
    out = {}
    for host in hosts:
        server = None
        if host.serial_number:
            server = index.by_serial.get(host.serial_number.strip().lower())
        server = server or index.by_name.get(short_name(host.name) or "")
        if server is not None:
            out[host.id] = server.id
    return out
