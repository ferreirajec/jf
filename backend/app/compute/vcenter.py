"""VMware vCenter Server (or a standalone ESXi host) through the vSphere API (pyVmomi).

Collection reads each kind of object with one paged PropertyCollector call per
datacenter, so it stays quick on large estates; the only per-object calls are the
CDP/LLDP hints of each connected host. ``fetch`` talks to the server, ``parse`` turns
what it read into the inventory and needs no network (unit-tested with built objects).
"""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import re
import ssl
from dataclasses import dataclass, field
from typing import Any

from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim, vmodl

from app.compute.base import (
    ClusterInfo,
    ComputeError,
    ComputeInventory,
    DatastoreInfo,
    HostHba,
    HostInfo,
    HostNic,
    NetworkInfo,
    NicPeer,
    VmDisk,
    VmInfo,
    VmkernelInfo,
    VmNic,
    norm_mac,
    norm_naa,
    norm_wwn,
)
from app.plugins.base import DiscoveryResult

PC = vmodl.query.PropertyCollector
PAGE = 1000

CLUSTER_PROPS = ["name", "summary", "configurationEx"]
RESOURCE_PROPS = ["name"]
HOST_PROPS = [
    "name",
    "parent",
    "summary.hardware",
    "summary.config.product",
    "runtime.connectionState",
    "runtime.powerState",
    "runtime.inMaintenanceMode",
    "hardware.systemInfo",
    "config.network.pnic",
    "config.network.vnic",
    "config.network.vswitch",
    "config.network.proxySwitch",
    "config.network.portgroup",
    "config.storageDevice.hostBusAdapter",
    "config.virtualNicManagerInfo.netConfig",
    "configManager.networkSystem",
    "configManager.iscsiManager",
    "vm",
]
VM_PROPS = [
    "name",
    "parent",
    "config.uuid",
    "config.instanceUuid",
    "config.template",
    "config.guestFullName",
    "config.version",
    "config.hardware.numCPU",
    "config.hardware.memoryMB",
    "config.hardware.device",
    "runtime.powerState",
    "runtime.host",
    "guest.hostName",
    "guest.ipAddress",
    "guest.net",
    "guest.toolsRunningStatus",
    "summary.storage.committed",
    "summary.storage.uncommitted",
    "datastore",
    "network",
]
FOLDER_PROPS = ["name", "parent"]
DATASTORE_PROPS = ["name", "summary", "info", "host", "vm"]
NETWORK_PROPS = ["name", "host", "vm"]
PORTGROUP_PROPS = ["key", "config.defaultPortConfig", "config.distributedVirtualSwitch"]
SWITCH_PROPS = ["name", "config.uplinkPortgroup"]

POWER = {"poweredOn": "on", "poweredOff": "off", "suspended": "suspended"}


@dataclass
class Obj:
    """One managed object as the PropertyCollector returned it."""

    ref: str  # managed object id, e.g. host-21
    type: str  # vim type name, e.g. vim.HostSystem
    props: dict[str, Any]

    def get(self, path: str, default: Any = None) -> Any:
        value = self.props.get(path)
        return default if value is None else value


@dataclass
class Datacenter:
    name: str
    ref: str
    clusters: list[Obj] = field(default_factory=list)
    resources: list[Obj] = field(default_factory=list)  # clusters and standalone hosts
    hosts: list[Obj] = field(default_factory=list)
    vms: list[Obj] = field(default_factory=list)
    folders: list[Obj] = field(default_factory=list)  # VM folders
    vm_root: str | None = None  # the datacenter's "vm" folder
    datastores: list[Obj] = field(default_factory=list)
    networks: list[Obj] = field(default_factory=list)
    portgroups: list[Obj] = field(default_factory=list)  # distributed port groups
    switches: list[Obj] = field(default_factory=list)  # distributed switches
    # host ref -> CDP/LLDP hints (vim.host.PhysicalNic.NetworkHint)
    hints: dict[str, list] = field(default_factory=dict)
    # host ref -> iSCSI adapter -> [(VMkernel port, physical NIC)] bound to it
    iscsi_bound: dict[str, dict[str, list[tuple[str, str | None]]]] = field(default_factory=dict)


@dataclass
class About:
    full_name: str | None = None
    api_type: str | None = None  # VirtualCenter | HostAgent
    version: str | None = None
    build: str | None = None
    instance_uuid: str | None = None


def ref_of(value: Any) -> str | None:
    return getattr(value, "_moId", None) if value is not None else None


def _ssl_context(verify_tls: bool) -> ssl.SSLContext:
    if verify_tls:
        return ssl.create_default_context()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _fault_message(exc: BaseException) -> str:
    msg = getattr(exc, "msg", None) or str(exc) or type(exc).__name__
    return re.sub(r"\s+", " ", msg).strip()


class VcenterDriver:
    platform = "vmware_vcenter"
    vendor = "VMware"

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        verify_tls: bool = True,
        timeout: float = 30,
    ):
        self.host, self.port = host, port
        self.username, self._password = username, password
        self.verify_tls, self.timeout = verify_tls, timeout

    async def __aenter__(self) -> VcenterDriver:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def probe(self) -> str:
        """Log in and read the product name and build (connection test)."""
        return await asyncio.to_thread(self._about)

    def _about(self) -> str:
        si = self._connect()
        try:
            a = si.RetrieveContent().about
            return f"{a.fullName} ({a.apiType})"
        except vmodl.MethodFault as exc:
            raise ComputeError(f"vSphere API: {_fault_message(exc)}") from exc
        finally:
            try:
                Disconnect(si)
            except Exception:  # noqa: BLE001 - the session expires on its own
                pass

    async def collect(self) -> DiscoveryResult:
        about, datacenters = await asyncio.to_thread(self._fetch)
        return result_of(about, parse(datacenters))

    # --- talking to the server ------------------------------------------------------

    def _connect(self):
        try:
            return SmartConnect(
                host=self.host,
                port=self.port,
                user=self.username,
                pwd=self._password,
                sslContext=_ssl_context(self.verify_tls),
                httpConnectionTimeout=self.timeout,
                connectionPoolTimeout=-1,
            )
        except vim.fault.InvalidLogin as exc:
            raise ComputeError("login refused: incorrect user name or password") from exc
        except ssl.SSLCertVerificationError as exc:
            raise ComputeError(
                f"TLS certificate not trusted ({exc.verify_message}); install the CA or "
                "turn off TLS verification for this device"
            ) from exc
        except vmodl.MethodFault as exc:
            raise ComputeError(f"login failed: {_fault_message(exc)}") from exc
        except TimeoutError as exc:
            raise ComputeError(f"no answer from {self.host}:{self.port}") from exc
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise ComputeError(f"cannot reach {self.host}:{self.port}: {exc}") from exc
        except Exception as exc:  # pyVmomi raises plain exceptions for non-vSphere answers
            raise ComputeError(
                f"{self.host}:{self.port} is not a vSphere API endpoint ({exc})"
            ) from exc

    def _fetch(self) -> tuple[About, list[Datacenter]]:
        si = self._connect()
        try:
            content = si.RetrieveContent()
            a = content.about
            about = About(a.fullName, a.apiType, a.version, a.build, a.instanceUuid)
            return about, fetch(content)
        except vmodl.MethodFault as exc:
            raise ComputeError(f"vSphere API: {_fault_message(exc)}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise ComputeError(f"connection lost: {exc}") from exc
        finally:
            try:
                Disconnect(si)
            except Exception:  # noqa: BLE001 - the session expires on its own
                pass


def retrieve(content, root, vimtype, paths: list[str]) -> list[Obj]:
    """All objects of ``vimtype`` under ``root``, with the given properties (paged)."""
    view = content.viewManager.CreateContainerView(root, [vimtype], True)
    try:
        traversal = PC.TraversalSpec(
            name="view", path="view", skip=False, type=vim.view.ContainerView
        )
        spec = PC.FilterSpec(
            objectSet=[PC.ObjectSpec(obj=view, skip=True, selectSet=[traversal])],
            propSet=[PC.PropertySpec(type=vimtype, pathSet=paths, all=False)],
        )
        collector = content.propertyCollector
        out: list[Obj] = []
        page = collector.RetrievePropertiesEx([spec], PC.RetrieveOptions(maxObjects=PAGE))
        while page is not None:
            for o in page.objects:
                out.append(
                    Obj(
                        o.obj._moId,
                        type(o.obj).__name__,
                        {p.name: p.val for p in o.propSet or ()},
                    )
                )
            page = collector.ContinueRetrievePropertiesEx(page.token) if page.token else None
        return out
    finally:
        view.Destroy()


def fetch(content) -> list[Datacenter]:
    out: list[Datacenter] = []
    for dc_obj in retrieve(
        content,
        content.rootFolder,
        vim.Datacenter,
        ["name", "hostFolder", "vmFolder", "datastoreFolder", "networkFolder"],
    ):
        host_folder = dc_obj.props["hostFolder"]
        vm_folder = dc_obj.props["vmFolder"]
        network_folder = dc_obj.props["networkFolder"]
        dc = Datacenter(name=dc_obj.props["name"], ref=dc_obj.ref, vm_root=ref_of(vm_folder))
        dc.clusters = retrieve(content, host_folder, vim.ClusterComputeResource, CLUSTER_PROPS)
        dc.resources = retrieve(content, host_folder, vim.ComputeResource, RESOURCE_PROPS)
        dc.hosts = retrieve(content, host_folder, vim.HostSystem, HOST_PROPS)
        dc.vms = retrieve(content, vm_folder, vim.VirtualMachine, VM_PROPS)
        dc.folders = retrieve(content, vm_folder, vim.Folder, FOLDER_PROPS)
        dc.datastores = retrieve(
            content, dc_obj.props["datastoreFolder"], vim.Datastore, DATASTORE_PROPS
        )
        dc.networks = retrieve(content, network_folder, vim.Network, NETWORK_PROPS)
        dc.portgroups = retrieve(
            content, network_folder, vim.dvs.DistributedVirtualPortgroup, PORTGROUP_PROPS
        )
        dc.switches = retrieve(content, network_folder, vim.DistributedVirtualSwitch, SWITCH_PROPS)
        for host in dc.hosts:
            system = host.props.get("configManager.networkSystem")
            if system is None or host.get("runtime.connectionState") != "connected":
                continue
            try:
                dc.hints[host.ref] = list(system.QueryNetworkHint() or ())
            except vmodl.MethodFault:
                pass  # no CDP/LLDP data (not supported or not allowed): the switch side tells
            dc.iscsi_bound[host.ref] = _iscsi_binding(host)
        out.append(dc)
    return out


def _iscsi_binding(host: Obj) -> dict[str, list[tuple[str, str | None]]]:
    """The VMkernel ports bound to each iSCSI adapter (port binding), and their uplink."""
    manager = host.props.get("configManager.iscsiManager")
    out: dict[str, list[tuple[str, str | None]]] = {}
    if manager is None:
        return out
    for adapter in host.get("config.storageDevice.hostBusAdapter", []):
        if not isinstance(adapter, vim.host.InternetScsiHba):
            continue
        try:
            ports = manager.QueryBoundVnics(iScsiHbaName=adapter.device) or ()
        except (vmodl.MethodFault, AttributeError):
            continue  # not supported (vcsim) or not allowed: the port group names tell
        out[adapter.device] = [(p.vnicDevice, getattr(p, "pnicDevice", None)) for p in ports]
    return out


# --- turning objects into the inventory ------------------------------------------------


def result_of(about: About, inventory: ComputeInventory) -> DiscoveryResult:
    is_vcenter = about.api_type == "VirtualCenter"
    return DiscoveryResult(
        sys_description=about.full_name,
        vendor="VMware",
        model="vCenter Server" if is_vcenter else "ESXi",
        firmware_version=about.version,
        device_type="hypervisor",
        compute=inventory,
    )


def parse(datacenters: list[Datacenter]) -> ComputeInventory:
    inventory = ComputeInventory()
    for dc in datacenters:
        _parse_datacenter(dc, inventory)
    return inventory


def _parse_datacenter(dc: Datacenter, inv: ComputeInventory) -> None:
    clusters = {c.ref: c.get("name") for c in dc.clusters}
    hosts = {h.ref: h.get("name") for h in dc.hosts}
    host_cluster = {h.ref: clusters.get(ref_of(h.get("parent"))) for h in dc.hosts}
    datastores = {d.ref: d.get("name") for d in dc.datastores}
    switches = {s.ref: s.get("name") for s in dc.switches}
    portgroup_keys = {p.get("key"): p.ref for p in dc.portgroups}
    networks = {n.ref: n.get("name") for n in dc.networks}

    for c in dc.clusters:
        summary = c.get("summary")
        config = c.get("configurationEx")
        inv.clusters.append(
            ClusterInfo(
                name=c.get("name"),
                ref=c.ref,
                datacenter=dc.name,
                host_count=getattr(summary, "numHosts", None),
                cpu_mhz=getattr(summary, "totalCpu", None),
                memory_bytes=getattr(summary, "totalMemory", None),
                ha_enabled=getattr(getattr(config, "dasConfig", None), "enabled", None),
                drs_enabled=getattr(getattr(config, "drsConfig", None), "enabled", None),
            )
        )

    vlans_by_portgroup: dict[str, set[str]] = {}
    hosts_by_portgroup: dict[str, set[str]] = {}
    for h in dc.hosts:
        host = _host(h, dc, host_cluster.get(h.ref), switches)
        inv.hosts.append(host)
        for pg in h.get("config.network.portgroup", []):
            name = pg.spec.name
            vlans_by_portgroup.setdefault(name, set()).add(_standard_vlan(pg.spec.vlanId))
            hosts_by_portgroup.setdefault(name, set()).add(host.name)

    folders = _folder_paths(dc)
    for v in dc.vms:
        vm = _vm(v, dc, hosts, host_cluster, datastores, networks, portgroup_keys, folders)
        inv.vms.append(vm)

    vms = inv.vms[-len(dc.vms) :] if dc.vms else []
    vms_on_network: dict[str, int] = {}
    vms_on_datastore: dict[str, int] = {}
    for vm in vms:
        for net in vm.networks:
            vms_on_network[net] = vms_on_network.get(net, 0) + 1
        for ds in vm.datastores:
            vms_on_datastore[ds] = vms_on_datastore.get(ds, 0) + 1

    for d in dc.datastores:
        store = _datastore(d, dc, hosts)
        store.vm_count = store.vm_count or vms_on_datastore.get(store.name, 0)
        inv.datastores.append(store)

    portgroups = {p.ref: p for p in dc.portgroups}
    uplinks = {ref_of(pg) for s in dc.switches for pg in s.get("config.uplinkPortgroup", [])}
    for n in dc.networks:
        name = n.get("name")
        pg = portgroups.get(n.ref)
        if pg is not None:
            port_config = pg.get("config.defaultPortConfig")
            # The switch lists its uplink port groups; vcsim leaves that list empty.
            is_uplink = n.ref in uplinks or "uplink" in (name or "").lower()
            kind = "uplink" if is_uplink else "distributed"
            switch = switches.get(ref_of(pg.get("config.distributedVirtualSwitch")))
            vlan = _dvs_vlan(getattr(port_config, "vlan", None))
        else:
            kind, switch = "standard", None
            vlan = ",".join(sorted(vlans_by_portgroup.get(name, set()) - {""})) or None
        net_hosts = sorted(
            {hosts[r] for r in (ref_of(x) for x in n.get("host", [])) if r in hosts}
            | hosts_by_portgroup.get(name, set())
        )
        inv.networks.append(
            NetworkInfo(
                name=name,
                ref=n.ref,
                datacenter=dc.name,
                kind=kind,
                switch=switch,
                vlan=vlan,
                hosts=net_hosts,
                vm_count=len(n.get("vm", [])) or vms_on_network.get(name, 0),
            )
        )


def _standard_vlan(vlan_id: int | None) -> str:
    if not vlan_id:
        return ""  # 0: untagged
    if vlan_id == 4095:
        return "trunk"
    return str(vlan_id)


def _dvs_vlan(spec: Any) -> str | None:
    if spec is None:
        return None
    if isinstance(spec, vim.dvs.VmwareDistributedVirtualSwitch.TrunkVlanSpec):
        ranges = [
            f"{r.start}" if r.start == r.end else f"{r.start}-{r.end}" for r in spec.vlanId or ()
        ]
        return ",".join(ranges) or "trunk"
    if isinstance(spec, vim.dvs.VmwareDistributedVirtualSwitch.PvlanSpec):
        return f"pvlan {spec.pvlanId}"
    vlan_id = getattr(spec, "vlanId", None)
    return str(vlan_id) if isinstance(vlan_id, int) and vlan_id else None


def _host(h: Obj, dc: Datacenter, cluster: str | None, switches: dict) -> HostInfo:
    hw = h.get("summary.hardware")
    product = h.get("summary.config.product")
    system_info = h.get("hardware.systemInfo")
    serial = getattr(system_info, "serialNumber", None) or _service_tag(hw)
    bound = dc.iscsi_bound.get(h.ref, {})
    nics, vmkernels = _host_network(h, dc, dc.hints.get(h.ref, []), switches, bound)
    return HostInfo(
        name=h.get("name"),
        ref=h.ref,
        datacenter=dc.name,
        cluster=cluster,
        uuid=getattr(hw, "uuid", None),
        vendor=getattr(hw, "vendor", None),
        model=getattr(hw, "model", None),
        serial_number=serial,
        cpu_model=getattr(hw, "cpuModel", None),
        cpu_sockets=getattr(hw, "numCpuPkgs", None),
        cpu_cores=getattr(hw, "numCpuCores", None),
        cpu_threads=getattr(hw, "numCpuThreads", None),
        cpu_mhz=getattr(hw, "cpuMhz", None),
        memory_bytes=getattr(hw, "memorySize", None),
        hypervisor=getattr(product, "fullName", None),
        version=getattr(product, "version", None),
        connection_state=h.get("runtime.connectionState"),
        power_state=POWER.get(h.get("runtime.powerState"), h.get("runtime.powerState")),
        maintenance=bool(h.get("runtime.inMaintenanceMode")),
        management_ip=_management_ip(h.get("config.network.vnic", [])),
        vm_count=len(h.get("vm", [])),
        nics=nics,
        hbas=[_hba(a, bound) for a in h.get("config.storageDevice.hostBusAdapter", [])],
        vmkernels=vmkernels,
    )


def _service_tag(hw: Any) -> str | None:
    """Older hosts give the serial number only as the "ServiceTag" identifying info
    (hardware.systemInfo.serialNumber exists from vSphere 6.7)."""
    for info in getattr(hw, "otherIdentifyingInfo", None) or ():
        key = getattr(getattr(info, "identifierType", None), "key", None)
        if key in ("ServiceTag", "SerialNumberTag", "EnclosureSerialNumberTag"):
            value = (info.identifierValue or "").strip()
            if value and value.lower() not in ("none", "not specified", "unknown"):
                return value
    return None


def _management_ip(vnics: list) -> str | None:
    """vmk0, or the first VMkernel port on a "Management" port group."""
    ordered = sorted(
        vnics,
        key=lambda v: (v.device != "vmk0", "management" not in (v.portgroup or "").lower()),
    )
    for vnic in ordered:
        ip = getattr(getattr(vnic.spec, "ip", None), "ipAddress", None)
        if ip:
            return ip
    return None


# What each VMkernel service is called in the inventory.
SERVICE = {
    "management": "management",
    "vmotion": "vmotion",
    "vsan": "vsan",
    "faulttolerancelogging": "ft",
    "vspherereplication": "replication",
    "vspherereplicationnfc": "replication",
    "vsphereprovisioning": "provisioning",
    "vsanwitness": "vsan-witness",
    "nvmetcp": "nvme-tcp",
}


def _host_network(
    h: Obj, dc: Datacenter, hints: list, switches: dict, bound: dict
) -> tuple[list[HostNic], list[VmkernelInfo]]:
    """The physical NICs with what they carry (port groups, VLANs, roles), and the
    VMkernel ports with their services and uplinks."""
    pnics = h.get("config.network.pnic", [])
    device_of = {p.key: p.device for p in pnics}
    uplink_of: dict[str, str] = {}  # pnic device -> virtual switch
    switch_uplinks: dict[str, list[str]] = {}  # virtual switch -> pnic devices
    for vswitch in h.get("config.network.vswitch", []):
        for key in vswitch.pnic or ():
            uplink_of[device_of.get(key, key)] = vswitch.name
            switch_uplinks.setdefault(vswitch.name, []).append(device_of.get(key, key))
    for proxy in h.get("config.network.proxySwitch", []):
        for key in proxy.pnic or ():
            uplink_of[device_of.get(key, key)] = proxy.dvsName
            switch_uplinks.setdefault(proxy.dvsName, []).append(device_of.get(key, key))

    # Port groups: name -> (switch, VLAN, uplinks it may use)
    groups: dict[str, tuple[str | None, str | None, list[str]]] = {}
    for pg in h.get("config.network.portgroup", []):
        spec = pg.spec
        order = getattr(
            getattr(getattr(pg, "computedPolicy", None), "nicTeaming", None), "nicOrder", None
        )
        chosen = list(getattr(order, "activeNic", None) or ()) + list(
            getattr(order, "standbyNic", None) or ()
        )
        uplinks = chosen or switch_uplinks.get(spec.vswitchName, [])
        groups[spec.name] = (spec.vswitchName, _standard_vlan(spec.vlanId) or None, uplinks)
    networks = {n.ref: n.get("name") for n in dc.networks}
    dvpg_by_key: dict[str, str] = {}
    uplink_groups = {ref_of(x) for sw in dc.switches for x in sw.get("config.uplinkPortgroup", [])}
    for pg in dc.portgroups:
        name = networks.get(pg.ref)
        if not name:
            continue
        dvpg_by_key[pg.get("key")] = name
        switch = switches.get(ref_of(pg.get("config.distributedVirtualSwitch")))
        if switch not in switch_uplinks or pg.ref in uplink_groups or "uplink" in name.lower():
            continue  # not on this host's switches, or the uplinks themselves
        members = {
            ref_of(x) for x in next((n.get("host", []) for n in dc.networks if n.ref == pg.ref), [])
        }
        if members and h.ref not in members:
            continue
        port_config = pg.get("config.defaultPortConfig")
        groups[name] = (
            switch,
            _dvs_vlan(getattr(port_config, "vlan", None)),
            switch_uplinks[switch],
        )

    # VMkernel ports and their services.
    services: dict[str, set[str]] = {}
    for nc in h.get("config.virtualNicManagerInfo.netConfig", []):
        devices = {c.key: c.device for c in getattr(nc, "candidateVnic", None) or ()}
        for key in getattr(nc, "selectedVnic", None) or ():
            device = devices.get(key) or key.rsplit("-", 1)[-1]
            services.setdefault(device, set()).add(
                SERVICE.get((nc.nicType or "").lower(), (nc.nicType or "").lower())
            )
    iscsi_vmk: dict[str, set[str]] = {}  # vmk -> pnics it is bound through
    for ports in bound.values():
        for vmk, pnic in ports:
            iscsi_vmk.setdefault(vmk, set())
            if pnic:
                iscsi_vmk[vmk].add(pnic)

    vmkernels: list[VmkernelInfo] = []
    for vnic in h.get("config.network.vnic", []):
        dvport = getattr(vnic.spec, "distributedVirtualPort", None)
        group = vnic.portgroup or dvpg_by_key.get(getattr(dvport, "portgroupKey", None))
        switch, vlan, uplinks = groups.get(group or "", (None, None, []))
        mine = set(services.get(vnic.device, set()))
        if vnic.device in iscsi_vmk or "iscsi" in (group or "").lower():
            mine.add("iscsi")
            uplinks = sorted(iscsi_vmk.get(vnic.device) or ()) or uplinks
        if "nfs" in (group or "").lower():
            mine.add("nfs")
        vmkernels.append(
            VmkernelInfo(
                name=vnic.device,
                ip=getattr(getattr(vnic.spec, "ip", None), "ipAddress", None) or None,
                portgroup=group,
                vlan=vlan,
                switch=switch,
                mtu=getattr(vnic.spec, "mtu", None),
                services=sorted(mine),
                uplinks=list(uplinks),
            )
        )
    vmk_on_group: dict[str, list[VmkernelInfo]] = {}
    for vmk in vmkernels:
        vmk_on_group.setdefault(vmk.portgroup or "", []).append(vmk)

    peers = {hint.device: _peer(hint) for hint in hints}
    nics = []
    for pnic in pnics:
        speed = getattr(pnic.linkSpeed, "speedMb", None) if pnic.linkSpeed else None
        carried, vlans, roles = [], set(), set()
        for name, (_, vlan, uplinks) in groups.items():
            vmks = vmk_on_group.get(name, [])
            # A VMkernel port bound for iSCSI goes out through its own uplink only.
            through = [v for v in vmks if pnic.device in v.uplinks]
            if pnic.device not in uplinks and not through:
                continue
            if vmks and not through:
                continue
            carried.append(name)
            if vlan:
                vlans.update(vlan.split(","))
            if vmks:
                for v in through:
                    roles.update(v.services or ["vmkernel"])
            else:
                roles.add("vm")
        nics.append(
            HostNic(
                name=pnic.device,
                mac=norm_mac(pnic.mac),
                speed_mbps=speed,
                link_up=pnic.linkSpeed is not None,
                switch=uplink_of.get(pnic.device),
                peer=peers.get(pnic.device),
                portgroups=sorted(carried),
                vlans=sorted(vlans, key=_vlan_key),
                roles=sorted(roles),
            )
        )
    return nics, vmkernels


def _vlan_key(vlan: str) -> tuple[int, str]:
    head = vlan.split("-")[0]
    return (int(head), vlan) if head.isdigit() else (1 << 16, vlan)


def _peer(hint: Any) -> NicPeer | None:
    cdp = getattr(hint, "connectedSwitchPort", None)
    if cdp is not None and (cdp.devId or cdp.portId):
        return NicPeer(
            protocol="cdp",
            system=cdp.devId,
            port=cdp.portId,
            address=cdp.address or cdp.mgmtAddr,
            platform=cdp.hardwarePlatform,
            vlan=cdp.vlan or None,
        )
    lldp = getattr(hint, "lldpInfo", None)
    if lldp is not None and (lldp.chassisId or lldp.portId):
        params = {p.key: p.value for p in lldp.parameter or ()}
        vlan = params.get("Vlan ID")
        return NicPeer(
            protocol="lldp",
            system=params.get("System Name"),
            port=lldp.portId,
            address=params.get("Management Address"),
            chassis_id=lldp.chassisId,
            platform=params.get("System Description"),
            vlan=int(vlan) if str(vlan or "").isdigit() else None,
        )
    return None


def _hba(adapter: Any, bound: dict | None = None) -> HostHba:
    if isinstance(adapter, vim.host.FibreChannelHba):
        kind = "fcoe" if isinstance(adapter, vim.host.FibreChannelOverEthernetHba) else "fc"
        return HostHba(
            name=adapter.device,
            kind=kind,
            wwpn=norm_wwn(adapter.portWorldWideName),
            wwnn=norm_wwn(adapter.nodeWorldWideName),
            model=adapter.model,
            status=adapter.status,
        )
    if isinstance(adapter, vim.host.InternetScsiHba):
        targets = [
            f"{t.address}:{t.port or 3260}"
            for t in list(adapter.configuredSendTarget or ())
            + list(adapter.configuredStaticTarget or ())
            if t.address
        ]
        return HostHba(
            name=adapter.device,
            kind="iscsi",
            iqn=adapter.iScsiName,
            model=adapter.model,
            status=adapter.status,
            targets=list(dict.fromkeys(targets)),
            bound_nics=[vmk for vmk, _ in (bound or {}).get(adapter.device, [])],
        )
    return HostHba(name=adapter.device, kind="local", model=adapter.model, status=adapter.status)


def _folder_paths(dc: Datacenter) -> dict[str, str]:
    """VM folder ref -> path below the datacenter's VM folder ("Prod/SQL")."""
    by_ref = {f.ref: f for f in dc.folders}
    paths: dict[str, str] = {}

    def path(ref: str | None, depth: int = 0) -> str:
        if ref is None or ref == dc.vm_root or ref not in by_ref or depth > 64:
            return ""
        if ref not in paths:
            folder = by_ref[ref]
            parent = path(ref_of(folder.get("parent")), depth + 1)
            paths[ref] = f"{parent}/{folder.get('name')}" if parent else folder.get("name")
        return paths[ref]

    for ref in by_ref:
        path(ref)
    return paths


DATASTORE_IN_PATH = re.compile(r"^\[([^\]]+)\]")


def _ips(values: list[str] | None) -> list[str]:
    out = []
    for value in values or ():
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if address.is_link_local or address.is_loopback:
            continue
        out.append(value)
    return out


def _vm(
    v: Obj,
    dc: Datacenter,
    hosts: dict,
    host_cluster: dict,
    datastores: dict,
    networks: dict,
    portgroup_keys: dict,
    folders: dict,
) -> VmInfo:
    host_ref = ref_of(v.get("runtime.host"))
    guest_nics = {n.deviceConfigId: n for n in v.get("guest.net", [])}
    nics: list[VmNic] = []
    disks: list[VmDisk] = []
    for device in v.get("config.hardware.device", []):
        label = getattr(getattr(device, "deviceInfo", None), "label", None) or str(device.key)
        if isinstance(device, vim.vm.device.VirtualEthernetCard):
            guest = guest_nics.get(device.key)
            nics.append(
                VmNic(
                    label=label,
                    mac=norm_mac(device.macAddress),
                    network=_nic_network(device.backing, networks, portgroup_keys),
                    connected=getattr(device.connectable, "connected", None),
                    ip_addresses=_ips(getattr(guest, "ipAddress", None)),
                )
            )
        elif isinstance(device, vim.vm.device.VirtualDisk):
            backing = device.backing
            file_name = getattr(backing, "fileName", None)
            datastore = datastores.get(ref_of(getattr(backing, "datastore", None)))
            if datastore is None and file_name:
                match = DATASTORE_IN_PATH.match(file_name)
                datastore = match.group(1) if match else None
            disks.append(
                VmDisk(
                    label=label,
                    size_bytes=device.capacityInBytes,
                    datastore=datastore,
                    path=file_name,
                    thin=getattr(backing, "thinProvisioned", None),
                )
            )
    ips: list[str] = []
    for value in [v.get("guest.ipAddress")] + [ip for n in nics for ip in n.ip_addresses]:
        if value and value not in ips and _ips([value]):
            ips.append(value)
    committed = v.get("summary.storage.committed")
    uncommitted = v.get("summary.storage.uncommitted") or 0
    memory_mb = v.get("config.hardware.memoryMB")
    return VmInfo(
        name=v.get("name"),
        ref=v.ref,
        datacenter=dc.name,
        uuid=v.get("config.uuid"),
        instance_uuid=v.get("config.instanceUuid"),
        host=hosts.get(host_ref),
        cluster=host_cluster.get(host_ref),
        folder=folders.get(ref_of(v.get("parent"))) or None,
        power_state=POWER.get(v.get("runtime.powerState"), "unknown"),
        template=bool(v.get("config.template")),
        guest_os=v.get("config.guestFullName"),
        guest_hostname=v.get("guest.hostName"),
        ip_addresses=ips,
        cpu_count=v.get("config.hardware.numCPU"),
        memory_bytes=memory_mb * 1024**2 if memory_mb is not None else None,
        provisioned_bytes=committed + uncommitted if committed is not None else None,
        used_bytes=committed,
        tools_status=v.get("guest.toolsRunningStatus"),
        version=v.get("config.version"),
        nics=nics,
        disks=disks,
        datastores=sorted(
            {datastores[r] for r in map(ref_of, v.get("datastore", [])) if r in datastores}
        ),
        networks=sorted({networks[r] for r in map(ref_of, v.get("network", [])) if r in networks}),
    )


def _nic_network(backing: Any, networks: dict, portgroup_keys: dict) -> str | None:
    if isinstance(backing, vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo):
        key = getattr(backing.port, "portgroupKey", None)
        return networks.get(portgroup_keys.get(key))
    network = networks.get(ref_of(getattr(backing, "network", None)))
    return network or getattr(backing, "deviceName", None)


def _datastore(d: Obj, dc: Datacenter, hosts: dict) -> DatastoreInfo:
    summary = d.get("summary")
    info = d.get("info")
    kind = getattr(summary, "type", None)
    remote_host = remote_path = None
    devices: list[str] = []
    if isinstance(info, vim.host.NasDatastoreInfo) and info.nas is not None:
        remote_host = info.nas.remoteHost or ", ".join(info.nas.remoteHostNames or ())
        remote_path = info.nas.remotePath
    elif isinstance(info, vim.host.VmfsDatastoreInfo) and info.vmfs is not None:
        devices = [n for n in (norm_naa(e.diskName) for e in info.vmfs.extent or ()) if n]
        if info.vmfs.local:
            kind = "local"
    elif isinstance(info, vim.host.LocalDatastoreInfo):
        kind = "local"
    mounted = [hosts[r] for r in (ref_of(m.key) for m in d.get("host", [])) if r in hosts]
    return DatastoreInfo(
        name=d.get("name"),
        ref=d.ref,
        datacenter=dc.name,
        kind=kind,
        capacity_bytes=getattr(summary, "capacity", None),
        free_bytes=getattr(summary, "freeSpace", None),
        url=getattr(summary, "url", None),
        accessible=getattr(summary, "accessible", None),
        remote_host=remote_host or None,
        remote_path=remote_path,
        devices=devices,
        hosts=sorted(mounted),
        vm_count=len(d.get("vm", [])),
    )
