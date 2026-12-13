"""HPE Morpheus VM Essentials (and HPE Morpheus Enterprise) through the Morpheus REST API.

Read only. The API is the same for both products (field names as in Morpheus' own Go SDK,
github.com/gomorpheus/morpheus-go-sdk, and CLI):

- POST /oauth/token?client_id=morph-api&grant_type=password&scope=write&username=…
  with the password in a form body; the answer carries ``access_token`` (Bearer).
- GET /api/ping: ``buildVersion`` of the appliance.
- GET /api/servers?vmHypervisor=true: the hypervisor hosts (HVM/KVM nodes, ESXi…);
  GET /api/servers?vm=true: the virtual machines, each with its ``parentServer``.
- GET /api/clusters: the clusters (VM Essentials: type ``mvm-cluster``) and their servers;
  GET /api/clusters/{id}/datastores: the datastores of each one.
- GET /api/networks: networks with their VLAN.

Lists are paged with ``max`` and ``offset``; ``meta.total`` gives the count.
The API reports no serial numbers or HBAs: hosts are matched to physical servers by name
and to switch ports by MAC address.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.compute.base import (
    ClusterInfo,
    ComputeError,
    ComputeInventory,
    DatastoreInfo,
    HostInfo,
    HostNic,
    NetworkInfo,
    VmDisk,
    VmInfo,
    VmNic,
    norm_mac,
)
from app.plugins.base import DiscoveryResult

PAGE = 100
POWER = {"on": "on", "off": "off", "suspended": "suspended", "paused": "suspended"}
# Morpheus' server status: provisioned once in service; otherwise provisioning, failed…
STATE = {"provisioned": "connected", "ok": "connected"}


class MorpheusDriver:
    platform = "hpe_morpheus"
    vendor = "HPE"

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
        netloc = f"[{host}]" if ":" in host else host
        self.base = f"https://{netloc}" + ("" if port == 443 else f":{port}")
        self._client = httpx.AsyncClient(
            base_url=self.base, verify=verify_tls, timeout=timeout, trust_env=False
        )

    async def __aenter__(self) -> MorpheusDriver:
        try:
            await self.login()
        except BaseException:
            await self._client.aclose()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    # --- HTTP --------------------------------------------------------------------------

    async def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return await self._client.request(method, path, **kwargs)
        except httpx.ConnectError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise ComputeError(
                    f"TLS certificate of {self.host} not trusted; install the CA or turn off "
                    "TLS verification for this device"
                ) from exc
            raise ComputeError(f"cannot reach {self.host}:{self.port}: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise ComputeError(f"no answer from {self.host}:{self.port}") from exc
        except httpx.HTTPError as exc:
            raise ComputeError(f"{self.host}:{self.port}: {exc}") from exc

    async def login(self) -> None:
        r = await self._send(
            "POST",
            "/oauth/token",
            params={
                "client_id": "morph-api",
                "grant_type": "password",
                "scope": "write",
                "username": self.username,
            },
            data={"password": self._password},
        )
        if r.status_code in (400, 401, 403):
            raise ComputeError("login refused: incorrect user name or password")
        if r.status_code != 200:
            raise ComputeError(f"login: HTTP {r.status_code} from {self.host}")
        try:
            token = r.json().get("access_token")
        except ValueError:
            token = None
        if not token:
            raise ComputeError(f"login: no access token from {self.host} (is it Morpheus?)")
        self._client.headers["Authorization"] = f"Bearer {token}"

    async def get(self, path: str, **params) -> dict:
        r = await self._send("GET", path, params=params)
        if r.status_code == 401:
            raise ComputeError("the API refused the session token")
        if r.status_code == 403:
            raise ComputeError(f"permission denied for {path}: the user needs read access")
        if r.status_code != 200:
            raise ComputeError(f"GET {path}: HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as exc:
            raise ComputeError(f"GET {path}: not JSON") from exc

    async def list(self, path: str, key: str, **params) -> list[dict]:
        """Every page of a list: ``max`` and ``offset``, until ``meta.total``."""
        items: list[dict] = []
        while True:
            page = await self.get(path, max=PAGE, offset=len(items), **params)
            batch = page.get(key) or []
            items.extend(batch)
            total = (page.get("meta") or {}).get("total")
            if not batch or total is None or len(items) >= int(total):
                return items

    # --- collection ----------------------------------------------------------------------

    async def collect(self) -> DiscoveryResult:
        version = None
        try:
            version = (await self.get("/api/ping")).get("buildVersion")
        except ComputeError:
            pass
        hosts = await self.list("/api/servers", "servers", vmHypervisor="true")
        vms = await self.list("/api/servers", "servers", vm="true")
        clusters = await self.list("/api/clusters", "clusters")
        host_ids = {h["id"] for h in hosts}
        clusters = [
            c
            for c in clusters
            if _is_hypervisor_cluster(c) or {s.get("id") for s in c.get("servers") or ()} & host_ids
        ]
        datastores: dict[int, list[dict]] = {}
        for c in clusters:
            datastores[c["id"]] = await self.list(
                f"/api/clusters/{c['id']}/datastores", "datastores"
            )
        networks = await self.list("/api/networks", "networks")
        inventory = parse(clusters, hosts, vms, datastores, networks)
        return DiscoveryResult(
            sys_name=self.host,
            sys_description=f"HPE Morpheus {version}" if version else "HPE Morpheus",
            vendor="HPE",
            model="Morpheus VM Essentials"
            if any(_is_hypervisor_cluster(c) for c in clusters)
            else "Morpheus",
            firmware_version=version,
            device_type="hypervisor",
            compute=inventory,
        )


def _is_hypervisor_cluster(cluster: dict) -> bool:
    kind = cluster.get("type") or {}
    return kind.get("code") in ("mvm-cluster", "kvm-cluster")


def _name(ref: Any) -> str | None:
    return ref.get("name") if isinstance(ref, dict) else None


def parse(
    clusters: list[dict],
    hosts: list[dict],
    vms: list[dict],
    datastores: dict[int, list[dict]],
    networks: list[dict],
) -> ComputeInventory:
    inv = ComputeInventory()
    cluster_of: dict[int, str] = {}
    for c in clusters:
        for s in c.get("servers") or ():
            cluster_of[s.get("id")] = c["name"]
    host_name = {h["id"]: h.get("name") for h in hosts}
    vm_count: dict[int, int] = {}
    for vm in vms:
        parent = (vm.get("parentServer") or {}).get("id")
        if parent is not None:
            vm_count[parent] = vm_count.get(parent, 0) + 1

    for h in hosts:
        cores = h.get("maxCores") or None
        per_socket = h.get("coresPerSocket") or None
        kind = h.get("computeServerType") or {}
        os = h.get("serverOs") or {}
        inv.hosts.append(
            HostInfo(
                name=h.get("hostname") or h.get("name"),
                ref=str(h["id"]),
                datacenter=_name(h.get("zone")),
                cluster=cluster_of.get(h["id"]),
                uuid=h.get("uuid") or None,
                cpu_sockets=cores // per_socket if cores and per_socket else None,
                cpu_cores=cores,
                memory_bytes=h.get("maxMemory") or None,
                hypervisor=os.get("name") or kind.get("name") or None,
                version=h.get("platformVersion") or os.get("osVersion") or None,
                connection_state=STATE.get(h.get("status") or "", h.get("status") or None),
                power_state=POWER.get(h.get("powerState") or "", "unknown"),
                management_ip=h.get("externalIp") or h.get("internalIp") or None,
                vm_count=vm_count.get(h["id"], 0),
                nics=[
                    HostNic(name=i.get("name") or "?", mac=norm_mac(i.get("macAddress")))
                    for i in h.get("interfaces") or ()
                ],
            )
        )
    by_host = {h.ref: h for h in inv.hosts}

    store_name: dict[int, str] = {}
    store_hosts: dict[int, set[str]] = {}
    for c in clusters:
        members = {
            by_host[str(s.get("id"))].name
            for s in c.get("servers") or ()
            if str(s.get("id")) in by_host
        }
        for ds in datastores.get(c["id"]) or ():
            store_name[ds["id"]] = ds.get("name")
            store_hosts.setdefault(ds["id"], set()).update(members)
            if any(d.ref == str(ds["id"]) for d in inv.datastores):
                continue
            free = ds.get("freeSpace")
            size = ds.get("storageSize") or ds.get("maxStorage")
            inv.datastores.append(
                DatastoreInfo(
                    name=ds.get("name"),
                    ref=str(ds["id"]),
                    datacenter=_name(ds.get("zone")) or _name(c.get("zone")),
                    kind=ds.get("type") or None,
                    capacity_bytes=size or None,
                    free_bytes=free if free is not None else None,
                    accessible=ds.get("online"),
                )
            )
    for d in inv.datastores:
        d.hosts = sorted(store_hosts.get(int(d.ref), ()))

    for vm in vms:
        parent = (vm.get("parentServer") or {}).get("id")
        host = by_host.get(str(parent))
        nics = [
            VmNic(
                label=i.get("name") or "nic",
                mac=norm_mac(i.get("macAddress")),
                network=_name(i.get("network")),
                connected=i.get("active"),
                ip_addresses=[ip for ip in (i.get("ipAddress"), i.get("ipv6Address")) if ip],
            )
            for i in vm.get("interfaces") or ()
        ]
        disks = [
            VmDisk(
                label=v.get("name") or "disk",
                size_bytes=v.get("maxStorage") or None,
                datastore=store_name.get(v.get("datastoreId")),
            )
            for v in vm.get("volumes") or ()
        ]
        ips: list[str] = []
        for ip in [vm.get("externalIp"), vm.get("internalIp")] + [
            ip for n in nics for ip in n.ip_addresses
        ]:
            if ip and ip not in ips:
                ips.append(ip)
        stats = vm.get("stats") or {}
        os = vm.get("serverOs") or {}
        inv.vms.append(
            VmInfo(
                name=vm.get("name"),
                ref=str(vm["id"]),
                datacenter=_name(vm.get("zone")),
                uuid=vm.get("uuid") or None,
                host=host.name if host else host_name.get(parent),
                cluster=host.cluster if host else None,
                power_state=POWER.get(vm.get("powerState") or "", "unknown"),
                guest_os=os.get("name") or vm.get("osType") or None,
                guest_hostname=vm.get("hostname") or None,
                ip_addresses=ips,
                cpu_count=vm.get("maxCores") or None,
                memory_bytes=vm.get("maxMemory") or None,
                provisioned_bytes=vm.get("maxStorage")
                or sum(d.size_bytes or 0 for d in disks)
                or None,
                used_bytes=stats.get("usedStorage") or None,
                tools_status="agent " + vm["agentVersion"]
                if vm.get("agentInstalled") and vm.get("agentVersion")
                else None,
                nics=nics,
                disks=disks,
                datastores=sorted({d.datastore for d in disks if d.datastore}),
                networks=sorted({n.network for n in nics if n.network}),
            )
        )

    for d in inv.datastores:
        d.vm_count = sum(1 for vm in inv.vms if d.name in vm.datastores)
    for net in networks:
        kind = net.get("type") or {}
        vlan = net.get("vlanId")
        name = net.get("displayName") or net.get("name")
        inv.networks.append(
            NetworkInfo(
                name=name,
                ref=str(net["id"]),
                datacenter=_name(net.get("zone")),
                kind=kind.get("name") or kind.get("code"),
                vlan=str(vlan) if vlan else None,
                vm_count=sum(
                    1 for vm in inv.vms if name in vm.networks or net.get("name") in vm.networks
                ),
            )
        )

    for c in clusters:
        members = [
            by_host[str(s.get("id"))] for s in c.get("servers") or () if str(s.get("id")) in by_host
        ]
        inv.clusters.append(
            ClusterInfo(
                name=c["name"],
                ref=str(c["id"]),
                datacenter=_name(c.get("zone")),
                host_count=len(members) or len(c.get("servers") or ()),
                memory_bytes=sum(h.memory_bytes or 0 for h in members) or None,
            )
        )
    return inv
