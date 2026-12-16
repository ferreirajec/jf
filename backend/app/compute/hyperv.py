"""Microsoft Hyper-V hosts and failover clusters through WinRM (PowerShell remoting).

One PowerShell script (``scripts/hyperv_inventory.ps1``, read only) runs on each host and
prints a JSON document: the host hardware, physical NICs, virtual switches, FC/iSCSI
initiator ports, disks and volumes, the VMs with their network adapters and virtual disks
and, on a cluster member, the cluster, its nodes and its Cluster Shared Volumes.

When the address given is a cluster (or one of its nodes), every other node is reached the
same way, directly from DataCenter Manager: running the script on a node and letting it
query the others would need credential delegation (the WinRM "double hop").

The script is sent on the command's standard input to a short bootstrap passed with
``-EncodedCommand`` (a command line is limited to 8 191 characters; the script is not).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import ntpath
import os
import re
import ssl
from dataclasses import dataclass
from importlib import resources
from typing import Any

import requests
from winrm.exceptions import (
    InvalidCredentialsError,
    WinRMError,
    WinRMOperationTimeoutError,
    WinRMTransportError,
)
from winrm.protocol import Protocol

from app.compute.base import (
    ClusterInfo,
    ComputeError,
    ComputeInventory,
    DatastoreInfo,
    HostHba,
    HostInfo,
    HostNic,
    NetworkInfo,
    VmDisk,
    VmInfo,
    VmkernelInfo,
    VmNic,
    norm_mac,
    norm_naa,
    norm_wwn,
)
from app.plugins.base import DiscoveryResult

log = logging.getLogger(__name__)

BOOTSTRAP = (
    "try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}; "
    "$s = $input | Out-String; & ([ScriptBlock]::Create($s))"
)
SCRIPT_NAME = "hyperv_inventory.ps1"
# Connection test: the host name and the OS, without the inventory.
PROBE_SCRIPT = (
    "'{0}, {1}, PowerShell {2}' -f [Environment]::MachineName, "
    "[Environment]::OSVersion.VersionString, $PSVersionTable.PSVersion"
)
POWER = {"Running": "on", "Off": "off", "Saved": "suspended", "Paused": "suspended"}


def ca_trust() -> str | None:
    """The system's CA certificates (as for vCenter), so a CA installed on the DCM server
    is trusted; None falls back to the certifi bundle."""
    paths = ssl.get_default_verify_paths()
    for path in (paths.cafile, paths.capath):
        if path and os.path.exists(path):
            return path
    return None


def script() -> str:
    return resources.files("app.compute").joinpath("scripts", SCRIPT_NAME).read_text("utf-8")


def encoded(command: str) -> str:
    return base64.b64encode(command.encode("utf-16-le")).decode("ascii")


@dataclass
class Reading:
    """What the script printed on one host, and the address that reached it."""

    address: str
    data: dict[str, Any]


class HypervDriver:
    platform = "microsoft_hyperv"
    vendor = "Microsoft"

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        verify_tls: bool = True,
        timeout: float = 30,
        auth: str = "ntlm",
    ):
        self.host, self.port = host, port
        self.username, self._password = username, password
        self.verify_tls, self.timeout = verify_tls, timeout
        self.auth = auth

    async def __aenter__(self) -> HypervDriver:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def probe(self) -> str:
        """Log in over WinRM and run a one-line PowerShell (connection test)."""
        out = await asyncio.to_thread(self.run, self.host, PROBE_SCRIPT)
        text = out.decode("utf-8-sig", "replace").strip()
        if not text:
            raise ComputeError(f"{self.host}: PowerShell gave no output")
        return f"PowerShell on {text.splitlines()[0]}"

    async def collect(self) -> DiscoveryResult:
        first = await asyncio.to_thread(self.read, self.host)
        readings = [first]
        errors: list[str] = []
        cluster = first.data.get("cluster")
        if cluster:
            me = (first.data.get("host") or {}).get("name", "").lower()
            for node in cluster.get("nodes") or ():
                if (node.get("name") or "").lower() == me:
                    continue
                reading, error = await asyncio.to_thread(self.read_node, node, cluster)
                if reading is not None:
                    readings.append(reading)
                else:
                    errors.append(error or "")
        return result_of(readings, errors)

    # --- WinRM ---------------------------------------------------------------------------

    def endpoint(self, address: str) -> str:
        scheme = "http" if self.port == 5985 else "https"
        netloc = f"[{address}]" if ":" in address else address
        return f"{scheme}://{netloc}:{self.port}/wsman"

    def read(self, address: str) -> Reading:
        out = self.run(address, script())
        try:
            data = json.loads(out.decode("utf-8-sig").strip() or "{}")
        except ValueError as exc:
            raise ComputeError(f"{address}: unexpected output from PowerShell: {exc}") from exc
        if not isinstance(data, dict):
            raise ComputeError(f"{address}: unexpected output from PowerShell")
        if data.get("error"):
            raise ComputeError(f"{address}: {data['error']}")
        return Reading(address, data)

    def read_node(self, node: dict, cluster: dict) -> tuple[Reading | None, str | None]:
        """A cluster node, by its address on a client-facing cluster network, else by name."""
        name = node.get("name") or "?"
        if (node.get("state") or "Up") != "Up":
            return None, f"node {name}: {node.get('state')}"
        domain = cluster.get("domain")
        candidates = list(node.get("addresses") or ())
        candidates.append(f"{name}.{domain}" if domain else name)
        last = None
        for address in candidates:
            try:
                return self.read(address), None
            except ComputeError as exc:
                last = str(exc)
                if "login refused" in last:
                    break
        return None, f"node {name}: {last}"

    def run(self, address: str, ps_script: str) -> bytes:
        protocol = Protocol(
            endpoint=self.endpoint(address),
            transport=self.auth,
            username=self.username,
            password=self._password,
            server_cert_validation="validate" if self.verify_tls else "ignore",
            ca_trust_path=ca_trust(),
            operation_timeout_sec=int(self.timeout),
            read_timeout_sec=int(self.timeout) + 10,
            proxy=None,  # never the environment's HTTP proxy: hosts are on the management network
        )
        try:
            shell = protocol.open_shell(codepage=65001)
            try:
                command = protocol.run_command(
                    shell,
                    "powershell.exe",
                    [
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-EncodedCommand",
                        encoded(BOOTSTRAP),
                    ],
                )
                protocol.send_command_input(shell, command, ps_script.encode("utf-8"), end=True)
                out, err, code = protocol.get_command_output(shell, command)
                protocol.cleanup_command(shell, command)
            finally:
                protocol.close_shell(shell)
        except InvalidCredentialsError as exc:
            raise ComputeError("login refused: incorrect user name or password") from exc
        except requests.exceptions.SSLError as exc:
            raise ComputeError(
                f"TLS certificate of {address} not trusted; install the CA or turn off TLS "
                "verification for this device"
            ) from exc
        except (requests.exceptions.Timeout, WinRMOperationTimeoutError) as exc:
            raise ComputeError(f"no answer from {address}:{self.port}") from exc
        except requests.exceptions.ConnectionError as exc:
            raise ComputeError(f"cannot reach {address}:{self.port} (is WinRM listening?)") from exc
        except WinRMTransportError as exc:
            raise ComputeError(f"WinRM on {address}: HTTP {exc.code}") from exc
        except WinRMError as exc:
            raise ComputeError(f"WinRM on {address}: {exc}") from exc
        if code != 0 and not out.strip():
            raise ComputeError(f"{address}: PowerShell exited with {code}: {_clixml(err)}")
        return out


def _clixml(err: bytes) -> str:
    """The first error line of PowerShell's CLIXML error stream, in plain text."""
    text = err.decode("utf-8", "replace")
    messages = re.findall(r'<S S="Error">(.*?)</S>', text)
    if messages:
        line = messages[0].replace("_x000D_", "").replace("_x000A_", " ")
        return re.sub(r"_x001B_\[[0-9;]*m", "", line).strip()
    return text.strip()[:300]


# --- turning the readings into the inventory -----------------------------------------------


def result_of(readings: list[Reading], errors: list[str] | None = None) -> DiscoveryResult:
    first = readings[0].data
    cluster = first.get("cluster")
    host = first.get("host") or {}
    inventory = parse(readings, errors or [])
    os_name = host.get("os") or "Windows Server"
    return DiscoveryResult(
        sys_name=(cluster or {}).get("name") or host.get("name"),
        sys_description=f"{os_name} {host.get('os_version') or ''}".strip(),
        vendor="Microsoft",
        model="Hyper-V failover cluster" if cluster else "Hyper-V",
        firmware_version=host.get("os_version"),
        device_type="hypervisor",
        compute=inventory,
    )


def parse(readings: list[Reading], errors: list[str]) -> ComputeInventory:
    inv = ComputeInventory()
    first = readings[0].data
    cluster = first.get("cluster")
    cluster_name = (cluster or {}).get("name")
    datacenter = (cluster or {}).get("domain") or _domain(first.get("host") or {})
    datastores: dict[str, DatastoreInfo] = {}
    networks: dict[str, NetworkInfo] = {}

    for reading in readings:
        host = _host(reading, cluster_name, datacenter)
        inv.hosts.append(host)
        _datastores(reading, host.name, cluster, datacenter, datastores)
        for vm in _vms(reading.data, host.name, cluster_name, datacenter, datastores):
            inv.vms.append(vm)
        _networks(reading.data, host.name, datacenter, networks, inv.vms)

    # Nodes that could not be read still belong in the inventory.
    read = {(h.ref or "").lower() for h in inv.hosts}
    for node in (cluster or {}).get("nodes") or ():
        name = node.get("name") or ""
        if name.lower() not in read:
            reason = next((e for e in errors if e.startswith(f"node {name}:")), None)
            if reason:
                log.warning("Hyper-V cluster %s: %s", cluster_name, reason)
            inv.hosts.append(
                HostInfo(
                    name=f"{name}.{datacenter}".lower() if datacenter else name,
                    ref=name,
                    datacenter=datacenter,
                    cluster=cluster_name,
                    connection_state="unreachable" if node.get("state") == "Up" else "down",
                )
            )

    if cluster:
        inv.clusters.append(
            ClusterInfo(
                name=cluster_name,
                ref=cluster_name,
                datacenter=datacenter,
                host_count=len(cluster.get("nodes") or ()),
                cpu_mhz=sum((h.cpu_mhz or 0) * (h.cpu_cores or 0) for h in inv.hosts) or None,
                memory_bytes=sum(h.memory_bytes or 0 for h in inv.hosts) or None,
                ha_enabled=True,  # failover clustering: clustered VMs restart elsewhere
                drs_enabled=None,
            )
        )
    by_name = {d.name: d for d in datastores.values()}
    for vm in inv.vms:
        for name in vm.datastores:
            if name in by_name:
                by_name[name].vm_count += 1
    inv.datastores = sorted(datastores.values(), key=lambda d: d.name)
    inv.networks = sorted(networks.values(), key=lambda n: n.name)
    return inv


def _domain(host: dict) -> str | None:
    """The host's AD domain; None for a workgroup member."""
    domain = host.get("domain")
    return domain if domain and "." in domain else None


def _host(reading: Reading, cluster: str | None, datacenter: str | None) -> HostInfo:
    data = reading.data
    h = data.get("host") or {}
    name = h.get("name") or reading.address
    domain = _domain(h)
    fqdn = f"{name}.{domain}".lower() if domain else name
    nics, vmkernels, hbas = _host_network(data)
    serial = (h.get("serial") or "").strip() or None
    up = h.get("boot_time") is not None
    return HostInfo(
        name=fqdn,
        ref=name,
        datacenter=datacenter,
        cluster=cluster,
        uuid=h.get("uuid"),
        vendor=h.get("vendor"),
        model=h.get("model"),
        serial_number=serial,
        cpu_model=(h.get("cpu_model") or "").strip() or None,
        cpu_sockets=h.get("sockets"),
        cpu_cores=h.get("cores"),
        cpu_threads=h.get("threads"),
        cpu_mhz=h.get("mhz"),
        memory_bytes=h.get("memory_bytes"),
        hypervisor=f"{h.get('os') or 'Windows'} (Hyper-V) {h.get('os_version') or ''}".strip(),
        version=h.get("os_version"),
        connection_state="connected",
        power_state="on" if up else None,
        maintenance=False,
        management_ip=reading.address,
        vm_count=len(data.get("vms") or ()),
        nics=nics,
        hbas=hbas,
        vmkernels=vmkernels,
    )


# What a host adapter is for, from its name ("Management", "LiveMigration", "SMB1"...).
_ROLE_NAMES = (
    (re.compile(r"manag|mgmt", re.I), "management"),
    (re.compile(r"live.?migr|\blm\b|migration", re.I), "live-migration"),
    (re.compile(r"iscsi", re.I), "iscsi"),
    (re.compile(r"smb|rdma|storage|s2d", re.I), "smb"),
    (re.compile(r"cluster|heartbeat|\bcsv\b", re.I), "cluster"),
    (re.compile(r"backup", re.I), "backup"),
)


def _roles_of(name: str | None) -> list[str]:
    return [role for pattern, role in _ROLE_NAMES if pattern.search(name or "")]


def _ips(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [ip for ip in value or () if ip]


def _host_network(data: dict) -> tuple[list[HostNic], list[VmkernelInfo], list[HostHba]]:
    """The physical NICs (with the VLANs and roles of what goes out through them), the
    host's own adapters (vNICs on the virtual switches, and physical NICs with an address
    of their own) and the storage adapters, with the iSCSI sessions."""
    by_description = {n.get("description"): n.get("name") for n in data.get("nics") or ()}
    teams = {t.get("description"): t.get("members") or [] for t in data.get("teams") or ()}
    members: dict[str, list[str]] = {}  # virtual switch -> physical NIC names
    uplink_of: dict[str, str] = {}
    for switch in data.get("switches") or ():
        for adapter in switch.get("adapters") or ():
            for member in teams.get(adapter) or [adapter]:
                uplink_of[member] = switch.get("name")
                if member in by_description:
                    members.setdefault(switch.get("name"), []).append(by_description[member])

    initiators: dict[str, list[str]] = {}  # local address -> "target:port"
    for c in data.get("iscsi") or ():
        if c.get("initiator") and c.get("target"):
            target = f"{c['target']}:{c.get('port') or 3260}"
            initiators.setdefault(c["initiator"], [])
            if target not in initiators[c["initiator"]]:
                initiators[c["initiator"]].append(target)

    # What each virtual switch carries: the VLANs of the VMs' adapters and of the host's.
    carried: dict[str, dict[str, set]] = {}

    def carry(switch: str | None, vlan: str | None, role: str | None, label: str | None):
        if not switch:
            return
        c = carried.setdefault(switch, {"vlans": set(), "roles": set(), "groups": set()})
        if vlan:
            c["vlans"].add(vlan)
        if role:
            c["roles"].add(role)
        if label:
            c["groups"].add(label)

    for vm in data.get("vms") or ():
        for a in vm.get("adapters") or ():
            if a.get("switch"):
                tagged = a.get("vlan_mode") == "Access" and a.get("vlan_id")
                carry(
                    a["switch"],
                    str(a["vlan_id"]) if tagged else None,
                    "vm",
                    _network_name(a["switch"], a),
                )

    vmkernels: list[VmkernelInfo] = []
    bound: set[str] = set()  # host adapters that carry an iSCSI session
    for v in data.get("host_vnics") or ():
        ips = _ips(v.get("ips"))
        vlan = str(v["vlan_id"]) if v.get("vlan_mode") == "Access" and v.get("vlan_id") else None
        roles = _roles_of(v.get("name"))
        name = f"vEthernet ({v.get('name')})"
        if any(ip in initiators for ip in ips):
            roles = sorted(set(roles) | {"iscsi"})
            bound.add(name)
        for role in roles or [None]:
            carry(v.get("switch"), vlan, role, f"{v.get('name')} (host)")
        vmkernels.append(
            VmkernelInfo(
                name=name,
                ip=ips[0] if ips else None,
                portgroup=v.get("name"),
                vlan=vlan,
                switch=v.get("switch"),
                services=roles,
                uplinks=sorted(members.get(v.get("switch"), [])),
            )
        )

    nics = []
    for nic in data.get("nics") or ():
        speed = nic.get("speed_bps")
        switch = uplink_of.get(nic.get("description"))
        c = carried.get(switch or "", {})
        vlans = set(c.get("vlans", ()))
        roles = set(c.get("roles", ()))
        ips = _ips(nic.get("ips"))
        tag = nic.get("vlan_id")
        if not switch and ips:
            # A NIC used on its own: its address is the host's, its VLAN the driver's.
            if tag and tag != "0":
                vlans.add(tag)
            roles |= set(_roles_of(nic.get("name")))
            if any(ip in initiators for ip in ips):
                roles.add("iscsi")
                bound.add(nic.get("name"))
            vmkernels.append(
                VmkernelInfo(
                    name=nic.get("name"),
                    ip=ips[0],
                    vlan=tag if tag and tag != "0" else None,
                    services=sorted(roles),
                    uplinks=[nic.get("name")],
                )
            )
        nics.append(
            HostNic(
                name=nic.get("name"),
                mac=norm_mac(nic.get("mac")),
                speed_mbps=int(speed // 1_000_000) if speed else None,
                link_up=nic.get("status") == "Up",
                switch=switch,
                portgroups=sorted(c.get("groups", ())),
                vlans=sorted(
                    vlans, key=lambda v: (not v.isdigit(), int(v) if v.isdigit() else 0, v)
                ),
                roles=sorted(roles),
            )
        )

    hbas = [_hba(p) for p in data.get("hbas") or ()]
    targets = sorted({t for ts in initiators.values() for t in ts})
    for hba in hbas:
        if hba.kind == "iscsi":
            hba.targets = targets
            hba.bound_nics = sorted(bound)
    if targets and not any(h.kind == "iscsi" for h in hbas):
        hbas.append(
            HostHba(name="iSCSI Initiator", kind="iscsi", targets=targets, bound_nics=sorted(bound))
        )
    return nics, vmkernels, hbas


def _hba(port: dict) -> HostHba:
    kind = (port.get("type") or "").lower()
    name = port.get("instance") or port.get("port") or "?"
    if "fibre" in kind:
        return HostHba(
            name=name,
            kind="fc",
            wwpn=norm_wwn(port.get("port")),
            wwnn=norm_wwn(port.get("node")),
            status="online",
        )
    if "iscsi" in kind:
        return HostHba(name=name, kind="iscsi", iqn=port.get("node"))
    return HostHba(name=name, kind=kind or "other")


def _norm_path(path: str) -> str:
    return path.rstrip("\\").lower()


def _datastores(
    reading: Reading,
    host: str,
    cluster: dict | None,
    datacenter: str | None,
    out: dict[str, DatastoreInfo],
) -> None:
    """CSVs (shared, once per cluster), local volumes, and the SAN LUNs under them."""
    data = reading.data
    disk_of: dict[str, dict] = {}
    for disk in data.get("disks") or ():
        for path in disk.get("paths") or ():
            disk_of[_norm_path(path)] = disk

    def devices(path: str) -> tuple[list[str], str | None]:
        disk = disk_of.get(_norm_path(path))
        if not disk:
            return [], None
        naa = norm_naa(disk.get("unique_id"))
        bus = disk.get("bus") or ""
        san = bus in ("Fibre Channel", "iSCSI", "SAS") and naa and naa.startswith("naa.")
        return ([naa] if san else []), bus

    for csv in (cluster or {}).get("csvs") or ():
        path = csv.get("path") or ""
        key = _norm_path(path)
        store = out.get(key)
        if store is None:
            store = out[key] = DatastoreInfo(
                name=ntpath.basename(path.rstrip("\\")) or csv.get("name"),
                ref=csv.get("name"),
                datacenter=datacenter,
                kind="CSV",
                capacity_bytes=csv.get("size"),
                free_bytes=csv.get("free"),
                url=path,
                accessible=csv.get("state") == "Online",
            )
        found, _ = devices(path)
        store.devices = sorted(set(store.devices) | set(found))
        store.hosts = sorted(set(store.hosts) | {host})

    for volume in data.get("volumes") or ():
        path = volume.get("path") or ""
        key = f"{host}|{_norm_path(path)}"
        found, _ = devices(path)
        letter = path.rstrip("\\")
        out[key] = DatastoreInfo(
            name=f"{host.split('.')[0]} {letter}"
            + (f" ({volume['label']})" if volume.get("label") else ""),
            ref=f"{host}:{letter}",
            datacenter=datacenter,
            kind="SAN" if found else "local",
            capacity_bytes=volume.get("size"),
            free_bytes=volume.get("free"),
            url=path,
            accessible=True,
            devices=found,
            hosts=[host],
        )


def _store_for(
    path: str, host: str, stores: dict[str, DatastoreInfo], datacenter: str | None
) -> DatastoreInfo | None:
    """The datastore a VM file lives on: the CSV or volume with the longest matching path,
    or an SMB share (added on the way)."""
    p = path.lower()
    if p.startswith("\\\\"):
        parts = path.lstrip("\\").split("\\")
        if len(parts) >= 2:
            server, share = parts[0], parts[1]
            key = f"smb|{server.lower()}|{share.lower()}"
            if key not in stores:
                stores[key] = DatastoreInfo(
                    name=f"\\\\{server}\\{share}",
                    ref=key,
                    datacenter=datacenter,
                    kind="SMB",
                    url=f"\\\\{server}\\{share}",
                    remote_host=server,
                    remote_path=share,
                )
            store = stores[key]
            if host not in store.hosts:
                store.hosts = sorted([*store.hosts, host])
            return store
        return None
    best: DatastoreInfo | None = None
    best_len = -1
    for store in stores.values():
        if store.kind == "SMB" or not store.url:
            continue
        if store.kind != "CSV" and host not in store.hosts:
            continue
        prefix = _norm_path(store.url)
        if (p == prefix or p.startswith(prefix + "\\")) and len(prefix) > best_len:
            best, best_len = store, len(prefix)
    return best


def _vms(
    data: dict, host: str, cluster: str | None, datacenter: str | None, stores: dict
) -> list[VmInfo]:
    out = []
    for vm in data.get("vms") or ():
        nics = []
        for a in vm.get("adapters") or ():
            network = a.get("switch")
            nics.append(
                VmNic(
                    label=a.get("name") or "Network Adapter",
                    mac=norm_mac(a.get("mac")),
                    network=_network_name(network, a) if network else None,
                    connected=a.get("connected"),
                    ip_addresses=[
                        ip for ip in a.get("ips") or () if not ip.lower().startswith("fe80")
                    ],
                )
            )
        disks = []
        names: set[str] = set()
        for d in vm.get("disks") or ():
            path = d.get("path")
            store = _store_for(path, host, stores, datacenter) if path else None
            if store is not None:
                names.add(store.name)
            disks.append(
                VmDisk(
                    label=d.get("controller") or "disk",
                    size_bytes=d.get("size"),
                    datastore=store.name if store else (None if path else "pass-through disk"),
                    path=path
                    or (f"physical disk {d.get('disk')}" if d.get("disk") is not None else None),
                    thin=(d.get("type") in ("Dynamic", "Differencing")) if d.get("type") else None,
                )
            )
        state = vm.get("state") or ""
        running = state == "Running"
        memory = vm.get("memory_assigned") if running else None
        ips: list[str] = []
        for n in nics:
            for ip in n.ip_addresses:
                if ip not in ips:
                    ips.append(ip)
        provisioned = sum(d.size_bytes or 0 for d in disks) or None
        used = sum(d.get("file_size") or 0 for d in vm.get("disks") or ()) or None
        out.append(
            VmInfo(
                name=vm.get("name"),
                ref=vm.get("id"),
                datacenter=datacenter,
                uuid=(vm.get("id") or "").lower() or None,
                host=host,
                cluster=cluster if vm.get("clustered") else None,
                folder=None,
                power_state=POWER.get(state, "unknown"),
                template=False,
                guest_os=vm.get("guest_os"),
                guest_hostname=vm.get("guest_hostname"),
                ip_addresses=ips,
                cpu_count=vm.get("cpu"),
                memory_bytes=memory or vm.get("memory_startup"),
                provisioned_bytes=provisioned,
                used_bytes=used,
                tools_status=vm.get("integration") or None,
                version=f"gen{vm.get('generation')} v{vm.get('version')}"
                if vm.get("generation")
                else vm.get("version"),
                nics=nics,
                disks=disks,
                datastores=sorted(names),
                networks=sorted({n.network for n in nics if n.network}),
            )
        )
    return out


def _network_name(switch: str, adapter: dict) -> str:
    """A virtual switch plus the VLAN the adapter is in: "vSwitch-Prod / VLAN 120"."""
    if adapter.get("vlan_mode") == "Access" and adapter.get("vlan_id"):
        return f"{switch} / VLAN {adapter['vlan_id']}"
    if adapter.get("vlan_mode") == "Trunk":
        return f"{switch} / trunk"
    return switch


def _networks(
    data: dict, host: str, datacenter: str | None, out: dict[str, NetworkInfo], vms: list[VmInfo]
) -> None:
    switches = {s.get("name"): s for s in data.get("switches") or ()}
    for name, switch in switches.items():
        net = out.setdefault(
            name,
            NetworkInfo(
                name=name,
                ref=name,
                datacenter=datacenter,
                kind=(switch.get("type") or "").lower() or None,
                switch=name,
            ),
        )
        if host not in net.hosts:
            net.hosts = sorted([*net.hosts, host])
    # One network per switch and VLAN that a VM uses.
    for vm in data.get("vms") or ():
        for a in vm.get("adapters") or ():
            switch = a.get("switch")
            if not switch:
                continue
            name = _network_name(switch, a)
            if name == switch:
                continue
            kind = (switches.get(switch, {}).get("type") or "").lower() or None
            vlan = (
                str(a["vlan_id"])
                if a.get("vlan_mode") == "Access"
                else a.get("vlan_list") or "trunk"
            )
            net = out.setdefault(
                name,
                NetworkInfo(
                    name=name, ref=name, datacenter=datacenter, kind=kind, switch=switch, vlan=vlan
                ),
            )
            if host not in net.hosts:
                net.hosts = sorted([*net.hosts, host])
    counts: dict[str, int] = {}
    for vm in vms:
        for n in vm.networks:
            counts[n] = counts.get(n, 0) + 1
    for name, net in out.items():
        net.vm_count = counts.get(name, 0)
