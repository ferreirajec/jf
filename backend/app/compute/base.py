"""Compute inventory a virtualisation manager driver reports."""

from __future__ import annotations

from dataclasses import dataclass, field


class ComputeError(Exception):
    """The manager refused a request or could not be reached; the message says why."""


@dataclass
class NicPeer:
    """The switch port at the other end of a host NIC, as the hypervisor sees it
    (CDP or LLDP)."""

    protocol: str  # cdp | lldp
    system: str | None = None
    port: str | None = None
    address: str | None = None
    chassis_id: str | None = None
    platform: str | None = None
    vlan: int | None = None


@dataclass
class HostNic:
    name: str
    mac: str | None = None
    speed_mbps: int | None = None
    link_up: bool | None = None
    switch: str | None = None  # virtual switch it is an uplink of
    peer: NicPeer | None = None
    # What the uplink carries: the port groups on it, their VLANs, and what they are for
    # (vm, management, vmotion, vsan, iscsi, nfs, ft, replication, provisioning).
    portgroups: list[str] = field(default_factory=list)
    vlans: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)


@dataclass
class HostHba:
    name: str
    kind: str  # fc | iscsi | fcoe | other
    wwpn: str | None = None  # aa:bb:…, lower case
    wwnn: str | None = None
    iqn: str | None = None
    model: str | None = None
    status: str | None = None
    targets: list[str] = field(default_factory=list)  # iSCSI targets, "address:port"
    bound_nics: list[str] = field(default_factory=list)  # VMkernel ports bound to it (iSCSI)


@dataclass
class VmkernelInfo:
    """A VMkernel port (ESXi) or host virtual NIC: the host's own address on a network."""

    name: str  # vmk0
    ip: str | None = None
    portgroup: str | None = None
    vlan: str | None = None
    switch: str | None = None
    mtu: int | None = None
    services: list[str] = field(default_factory=list)  # management, vmotion, vsan, iscsi…
    uplinks: list[str] = field(default_factory=list)  # physical NICs it goes out through


@dataclass
class ClusterInfo:
    name: str
    ref: str | None = None
    datacenter: str | None = None
    host_count: int | None = None
    cpu_mhz: int | None = None
    memory_bytes: int | None = None
    ha_enabled: bool | None = None
    drs_enabled: bool | None = None


@dataclass
class HostInfo:
    name: str
    ref: str | None = None
    datacenter: str | None = None
    cluster: str | None = None
    uuid: str | None = None
    vendor: str | None = None
    model: str | None = None
    serial_number: str | None = None
    cpu_model: str | None = None
    cpu_sockets: int | None = None
    cpu_cores: int | None = None
    cpu_threads: int | None = None
    cpu_mhz: int | None = None
    memory_bytes: int | None = None
    hypervisor: str | None = None
    version: str | None = None
    connection_state: str | None = None
    power_state: str | None = None
    maintenance: bool = False
    management_ip: str | None = None
    vm_count: int = 0
    nics: list[HostNic] = field(default_factory=list)
    hbas: list[HostHba] = field(default_factory=list)
    vmkernels: list[VmkernelInfo] = field(default_factory=list)


@dataclass
class VmNic:
    label: str
    mac: str | None = None
    network: str | None = None
    connected: bool | None = None
    ip_addresses: list[str] = field(default_factory=list)


@dataclass
class VmDisk:
    label: str
    size_bytes: int | None = None
    datastore: str | None = None
    path: str | None = None
    thin: bool | None = None


@dataclass
class VmInfo:
    name: str
    ref: str | None = None
    datacenter: str | None = None
    uuid: str | None = None
    instance_uuid: str | None = None
    host: str | None = None
    cluster: str | None = None
    folder: str | None = None
    power_state: str | None = None  # on | off | suspended | unknown
    template: bool = False
    guest_os: str | None = None
    guest_hostname: str | None = None
    ip_addresses: list[str] = field(default_factory=list)
    cpu_count: int | None = None
    memory_bytes: int | None = None
    provisioned_bytes: int | None = None
    used_bytes: int | None = None
    tools_status: str | None = None
    version: str | None = None
    nics: list[VmNic] = field(default_factory=list)
    disks: list[VmDisk] = field(default_factory=list)
    datastores: list[str] = field(default_factory=list)
    networks: list[str] = field(default_factory=list)


@dataclass
class DatastoreInfo:
    name: str
    ref: str | None = None
    datacenter: str | None = None
    kind: str | None = None
    capacity_bytes: int | None = None
    free_bytes: int | None = None
    url: str | None = None
    accessible: bool | None = None
    remote_host: str | None = None
    remote_path: str | None = None
    devices: list[str] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    vm_count: int = 0


@dataclass
class NetworkInfo:
    name: str
    ref: str | None = None
    datacenter: str | None = None
    kind: str | None = None
    switch: str | None = None
    vlan: str | None = None
    hosts: list[str] = field(default_factory=list)
    vm_count: int = 0


@dataclass
class ComputeInventory:
    clusters: list[ClusterInfo] = field(default_factory=list)
    hosts: list[HostInfo] = field(default_factory=list)
    vms: list[VmInfo] = field(default_factory=list)
    datastores: list[DatastoreInfo] = field(default_factory=list)
    networks: list[NetworkInfo] = field(default_factory=list)


def norm_wwn(value: str | int | None) -> str | None:
    """WWNs as the SAN switches give them: 16 hex digits, colon separated, lower case.
    vSphere reports them as 64-bit integers (possibly negative), Hyper-V as plain hex."""
    if value is None or value == "":
        return None
    if isinstance(value, int):
        digits = f"{value & 0xFFFFFFFFFFFFFFFF:016x}"
    else:
        digits = "".join(c for c in str(value).lower() if c in "0123456789abcdef")
        if len(digits) != 16:
            return None
    return ":".join(digits[i : i + 2] for i in range(0, 16, 2))


def norm_mac(value: str | None) -> str | None:
    if not value:
        return None
    digits = "".join(c for c in value.lower() if c in "0123456789abcdef")
    if len(digits) != 12:
        return None
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


NETAPP_NAA_PREFIX = "600a0980"


def netapp_naa(serial: str | None) -> str | None:
    """The SCSI device id a host sees for an ONTAP LUN: NetApp's NAA prefix followed by
    the LUN serial number in hex ("naa.600a0980" + hex(serial))."""
    if not serial:
        return None
    return "naa." + NETAPP_NAA_PREFIX + serial.encode().hex()


def scsi_key(naa: str | None) -> str | None:
    """The identifier without its "naa." / "eui." prefix: an array reports "eui.<id>" while
    a Windows host gives the bare hex, which norm_naa turns into "naa.<id>"."""
    if not naa:
        return None
    for prefix in ("naa.", "eui."):
        if naa.startswith(prefix):
            return naa[len(prefix) :]
    return naa


def norm_naa(value: str | None) -> str | None:
    """ "naa.600A0980…", "eui.…", "600a0980…" -> "naa.600a0980…" (lower case)."""
    if not value:
        return None
    value = value.strip().lower()
    if value.startswith(("naa.", "eui.", "t10.")):
        return value
    if all(c in "0123456789abcdef" for c in value) and len(value) in (16, 32):
        return "naa." + value
    return value
