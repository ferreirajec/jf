"""The data center diagram: every layer of the inventory on one map, and the cables between
them.

- network: switches, routers and firewalls, and the LLDP/CDP links between them (the
  network topology), with neighbours that are not in the inventory;
- compute: the hypervisor hosts the virtualisation managers report, grouped by cluster, with
  their VMs and, on HPE SimpliVity nodes, the state of the node; physical servers in the
  inventory that are no hypervisor host; SimpliVity nodes no manager reports;
- san: the Fibre Channel switches, by fabric;
- storage: the storage arrays.

Links: switch to switch (LLDP/CDP and FC ISLs, from the topology), host NIC to switch port and
host HBA to SAN switch port (the compute connections), array target port to SAN switch (the
fabric logins), and cluster to array (the datastores backed by its volumes and LUNs).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.compute import connections, hci
from app.compute.drivers import HCI_PLATFORMS
from app.core.config import get_settings
from app.models import (
    ComputeDatastore,
    ComputeHost,
    Device,
    DeviceType,
    HciCluster,
    HciDatastore,
    HciHost,
    SanLogin,
    StorageSvm,
    TopologyPosition,
)
from app.netnames import normalize_port, short_name
from app.san.service import SUFFIX, fabric_key, fabrics
from app.topology import build_topology, device_key

POSITION_PREFIX = "dc:"  # saved positions of this diagram, apart from the network map's

NETWORK_TYPES = {DeviceType.SWITCH, DeviceType.ROUTER, DeviceType.FIREWALL, DeviceType.OTHER}
LAYERS = ("network", "compute", "san", "storage")


@dataclass
class DcLink:
    source_port: str | None
    target_port: str | None
    detail: str | None = None  # protocols, MAC/WWPN, datastore
    status: str = "ok"  # ok | down | one-end
    vlans: list[str] = field(default_factory=list)  # carried by the host NIC
    roles: list[str] = field(default_factory=list)  # management, vmotion, iscsi, vm...
    # The switch port's VLAN configuration ("trunk 10,20 native 10", "access 30") and
    # what disagrees with the VLANs the host uses on it.
    switch_vlans: str | None = None
    issues: list[str] = field(default_factory=list)


@dataclass
class DcNode:
    id: str
    layer: str  # network | compute | san | storage
    kind: str  # device | host | server | hci-node | external | array-port
    label: str
    group: str | None = None  # id of the group (cluster) it is drawn in
    device_id: int | None = None
    compute_host_id: int | None = None
    management_ip: str | None = None
    vendor: str | None = None
    model: str | None = None
    device_type: str | None = None
    status: str = "ok"  # ok | warning | error | down | unknown
    lines: list[str] = field(default_factory=list)  # what the box shows under the name
    # Hosts: every NIC and HBA with what it carries and where it is plugged in, and the
    # VMkernel ports (vSphere).
    ports: list[dict] = field(default_factory=list)
    vmkernels: list[dict] = field(default_factory=list)
    x: float | None = None
    y: float | None = None


@dataclass
class DcGroup:
    id: str
    layer: str
    label: str
    kind: str  # cluster | hci-cluster | fabric
    detail: str | None = None
    status: str = "ok"
    x: float | None = None
    y: float | None = None


@dataclass
class DcEdge:
    source: str
    target: str
    kind: str  # ethernet | iscsi | fc | storage
    links: list[DcLink] = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.source}|{self.target}"


@dataclass
class Datacenter:
    nodes: list[DcNode]
    groups: list[DcGroup]
    edges: list[DcEdge]
    sites: list[str]
    counts: dict[str, int]


_DEVICE_STATUS = {"online": "ok", "unreachable": "down", "maintenance": "warning"}
_RANK = {"ok": 0, "unknown": 1, "warning": 2, "error": 3, "down": 3}


def _worse(a: str, b: str) -> str:
    return a if _RANK.get(a, 0) >= _RANK.get(b, 0) else b


def _device_status(d: Device) -> str:
    status = _DEVICE_STATUS.get(d.status, "unknown")
    if d.health_status in ("critical",):
        status = _worse(status, "error")
    elif d.health_status in ("warning",):
        status = _worse(status, "warning")
    return status


def _host_status(h: ComputeHost) -> str:
    if (h.connection_state or "").lower() not in ("connected", "") or (
        h.power_state or ""
    ).lower() == "off":
        return "down"
    if h.maintenance:
        return "warning"
    return "ok"


def _ports(h: ComputeHost) -> list[dict]:
    """The host's NICs and storage adapters, for the details panel."""
    out = []
    for nic in h.nics or ():
        out.append(
            {
                "name": nic.get("name"),
                "kind": "nic",
                "address": nic.get("mac"),
                "speed_mbps": nic.get("speed_mbps"),
                "roles": list(nic.get("roles") or ()),
                "vlans": list(nic.get("vlans") or ()),
                "portgroups": list(nic.get("portgroups") or ()),
                "switch": None,
                "switch_port": None,
                "switch_vlans": None,
                "issues": [],
                "status": "down" if nic.get("link_up") is False else "ok",
            }
        )
    for hba in h.hbas or ():
        kind = hba.get("kind")
        if kind not in ("fc", "fcoe", "iscsi"):
            continue
        out.append(
            {
                "name": hba.get("name"),
                "kind": "fc" if kind in ("fc", "fcoe") else "iscsi",
                "address": hba.get("wwpn") or hba.get("iqn"),
                "speed_mbps": None,
                "roles": ["iscsi"] if kind == "iscsi" else [],
                "vlans": [],
                "portgroups": list(hba.get("bound_nics") or ()),
                "switch": None,
                "switch_port": None,
                "targets": [],
                "status": "down"
                if (hba.get("status") or "").lower() in ("offline", "linkdown")
                else "ok",
            }
        )
    return out


def _annotate_port(node: DcNode, c: connections.Connection) -> None:
    """Where a host port is plugged in (switch, SAN switch) or what it logs in to (iSCSI)."""
    port = next((p for p in node.ports if p["name"] == c.source_port), None)
    if port is None:
        return
    if c.kind == "iscsi":
        lif = ":".join(x for x in (c.target_detail, c.target_port) if x)
        where = " ".join(x for x in (c.target_name, f"({lif})" if lif else None) if x)
        port.setdefault("targets", []).append(
            f"{c.source_detail} → {where}" if where else c.source_detail
        )
        return
    if c.target_name or c.target_port:
        switches = [x for x in (port["switch"], c.target_name) if x]
        port["switch"] = ", ".join(dict.fromkeys(switches)) or None
        ports = [x for x in (port["switch_port"], c.target_port) if x]
        port["switch_port"] = ", ".join(dict.fromkeys(ports)) or None
    if c.switch_port and "switch_vlans" in port:
        port["switch_vlans"] = switch_vlans(c.switch_port)
    if c.issues and "issues" in port:
        port["issues"] += c.issues
    if c.status == "down":
        port["status"] = "down"


def switch_vlans(p: dict | None) -> str | None:
    """``{"mode": "trunk", "allowed_vlans": "10,20", "native_vlan": 10}`` ->
    ``trunk 10,20 (native 10)``."""
    if not p or not p.get("mode"):
        return None
    if p["mode"] == "trunk":
        allowed = p.get("allowed_vlans")
        text = "trunk " + ("all" if allowed == "1-4094" else allowed or "none")
        return f"{text} (native {p['native_vlan']})" if p.get("native_vlan") else text
    if p["mode"] == "access":
        return f"access {p['access_vlan']}" if p.get("access_vlan") else "access"
    return p["mode"]


def _take_same_cable(
    edges: dict, host: str, switch: str, host_port: str | None, switch_port: str | None
) -> str | None:
    """The cable a switch reported by LLDP/CDP that the host also reports: taken off the
    network map's edge (the host's view, with VLANs, replaces it). Returns how the switch saw
    it (e.g. "LLDP"), for the detail."""
    want = {normalize_port(host_port), normalize_port(switch_port)}
    for key in [k for k in edges if k[0] == "ethernet" and {k[1], k[2]} == {host, switch}]:
        de = edges[key]
        for link in de.links:
            if {normalize_port(link.source_port), normalize_port(link.target_port)} == want:
                de.links.remove(link)
                if not de.links:
                    del edges[key]
                return f"seen by switch ({link.detail})" if link.detail else "seen by switch"
    return None


def _gb(n: int | None) -> str:
    return f"{round(n / 1024**3)} GB" if n else "?"


async def build_datacenter(db: AsyncSession, site: str | None = None) -> Datacenter:
    devices = list(await db.scalars(select(Device).order_by(Device.hostname)))
    by_id = {d.id: d for d in devices}
    sites = sorted({d.site for d in devices if d.site})
    in_site = {d.id for d in devices if site is None or d.site == site}

    nodes: dict[str, DcNode] = {}
    groups: dict[str, DcGroup] = {}
    edges: dict[tuple[str, str, str], DcEdge] = {}

    def edge(a: str, b: str, kind: str) -> DcEdge:
        source, target = sorted((a, b))
        return edges.setdefault((kind, source, target), DcEdge(source, target, kind))

    def device_node(d: Device, layer: str, kind: str = "device") -> DcNode:
        key = device_key(d.id)
        if key not in nodes:
            nodes[key] = DcNode(
                id=key,
                layer=layer,
                kind=kind,
                label=d.hostname,
                device_id=d.id,
                management_ip=d.management_ip,
                vendor=d.vendor,
                model=d.model,
                device_type=d.device_type,
                status=_device_status(d),
                lines=[x for x in (" ".join(filter(None, [d.vendor, d.model])),) if x],
            )
        return nodes[key]

    # --- compute: hypervisor hosts by cluster --------------------------------------------
    hosts = list(await db.scalars(select(ComputeHost).order_by(ComputeHost.name)))
    managers = {d.id: d for d in devices if d.device_type == DeviceType.HYPERVISOR}
    hosts = [h for h in hosts if h.device_id in in_site]
    servers = await connections.servers_for_hosts(db, hosts)
    host_node: dict[tuple[int, str], str] = {}  # (manager, host name) -> node id
    short_host: dict[str, str] = {}  # short name / management IP -> node id
    for h in hosts:
        manager = managers.get(h.device_id)
        mname = manager.hostname if manager else f"manager {h.device_id}"
        gid = f"cluster:{h.device_id}:{h.cluster or ''}"
        if gid not in groups:
            groups[gid] = DcGroup(
                gid,
                "compute",
                h.cluster or f"{mname} (standalone hosts)",
                "cluster",
                detail=f"{mname}" + (f" · {manager.model}" if manager and manager.model else ""),
            )
        server = by_id.get(servers.get(h.id, -1))
        nid = f"host:{h.id}"
        nodes[nid] = DcNode(
            id=nid,
            layer="compute",
            kind="host",
            label=h.name,
            group=gid,
            device_id=server.id if server else None,
            compute_host_id=h.id,
            management_ip=h.management_ip,
            vendor=h.vendor,
            model=h.model,
            status=_host_status(h),
            lines=[
                x
                for x in (
                    " ".join(filter(None, [h.vendor, h.model])),
                    f"{h.vm_count} VM(s) · {h.cpu_cores or '?'} cores · {_gb(h.memory_bytes)}",
                    "maintenance" if h.maintenance else None,
                )
                if x
            ],
        )
        nodes[nid].ports = _ports(h)
        nodes[nid].vmkernels = list(h.vmkernels or ())
        host_node[(h.device_id, h.name)] = nid
        for key in (short_name(h.name), h.management_ip):
            if key:
                short_host.setdefault(key.lower(), nid)
        groups[gid].status = _worse(groups[gid].status, nodes[nid].status)
    matched_servers = set(servers.values())

    # --- compute: HPE SimpliVity nodes, on their host or on their own ---------------------
    settings = get_settings()
    for fed in (d for d in devices if d.api_platform in HCI_PLATFORMS and d.id in in_site):
        clusters = list(await db.scalars(select(HciCluster).where(HciCluster.device_id == fed.id)))
        nodes_ = list(await db.scalars(select(HciHost).where(HciHost.device_id == fed.id)))
        stores = list(
            await db.scalars(select(HciDatastore).where(HciDatastore.device_id == fed.id))
        )
        findings = hci.checks(
            clusters,
            nodes_,
            stores,
            settings.storage_max_pool_usage_percent,
            settings.alert_pool_critical_percent,
        )
        for c in clusters:
            arbiter = (
                f"Arbiter {c.arbiter_address} "
                + ("connected" if c.arbiter_connected else "not connected")
                if c.arbiter_address
                else "no Arbiter"
            )
            worst = "ok"
            for f in findings:
                if f.target == f"cluster {c.name}" or (
                    f.target.startswith("host ") and f.target[5:] in (c.members or [])
                ):
                    worst = _worse(worst, f.severity)
            gid = f"hci:{fed.id}:{c.name}"
            groups[gid] = DcGroup(
                gid,
                "compute",
                f"SimpliVity {c.name}",
                "hci-cluster",
                detail=f"OmniStack {c.version or '?'} · {arbiter}",
                status=worst,
            )
        for n in nodes_:
            worst = "ok"
            for f in findings:
                if f.target == f"host {n.name}":
                    worst = _worse(worst, f.severity)
            line = (
                f"SimpliVity {n.cluster or ''} · OmniStack {n.version or '?'} "
                f"· OVC {n.state or '?'}"
            )
            nid = next(
                (
                    short_host[k.lower()]
                    for k in (short_name(n.name), n.management_ip)
                    if k and k.lower() in short_host
                ),
                None,
            )
            if nid is not None:
                node = nodes[nid]
                node.lines.append(line)
                node.status = _worse(node.status, worst)
                groups[node.group].status = _worse(groups[node.group].status, worst)
                hg = groups.get(f"hci:{fed.id}:{n.cluster}")
                group = groups[node.group]
                if hg and hg.label not in (group.detail or ""):
                    group.detail = f"{group.detail} · {hg.label}: {hg.detail}"
                    group.status = _worse(group.status, hg.status)
                continue
            nid = f"hci-node:{n.id}"
            nodes[nid] = DcNode(
                id=nid,
                layer="compute",
                kind="hci-node",
                label=n.name,
                group=f"hci:{fed.id}:{n.cluster}" if n.cluster else None,
                device_id=fed.id,
                management_ip=n.management_ip,
                model=n.model,
                status=worst,
                lines=[x for x in (n.model, line) if x],
            )
            for key in (short_name(n.name), n.management_ip):
                if key:
                    short_host.setdefault(key.lower(), nid)
        # Groups of SimpliVity clusters whose nodes all sit on hypervisor hosts stay empty.
    used_groups = {n.group for n in nodes.values() if n.group}
    for gid in [g for g in groups if g not in used_groups]:
        del groups[gid]

    # --- devices: network, SAN, storage, servers ----------------------------------------
    for d in devices:
        if d.id not in in_site:
            continue
        if d.device_type in NETWORK_TYPES:
            device_node(d, "network")
        elif d.device_type == DeviceType.SAN_SWITCH:
            device_node(d, "san")
        elif d.device_type == DeviceType.STORAGE:
            device_node(d, "storage")
        elif d.device_type == DeviceType.SERVER and d.id not in matched_servers:
            device_node(d, "compute", "server")

    # --- switch to switch, and whatever else LLDP/CDP saw -------------------------------
    topology = await build_topology(db, site=site, include_external=True)
    topo_nodes = {n.id: n for n in topology.nodes}

    def place(topo_id: str) -> str | None:
        """The diagram node a topology node is, or None to leave it out."""
        if topo_id in nodes:
            return topo_id
        n = topo_nodes[topo_id]
        if n.kind == "external":
            for key in (short_name(n.label), n.management_ip):
                if key and key.lower() in short_host:
                    return short_host[key.lower()]
            if topo_id not in nodes:
                nodes[topo_id] = DcNode(
                    id=topo_id,
                    layer="network",
                    kind="external",
                    label=n.label,
                    management_ip=n.management_ip,
                    model=n.platform,
                    status="unknown",
                    lines=[x for x in (n.platform,) if x],
                )
            return topo_id
        if n.device is not None and n.device.id in matched_servers:
            # A server that is a hypervisor host: the host stands for it.
            return next(
                (k for k, v in nodes.items() if v.kind == "host" and v.device_id == n.device.id),
                None,
            )
        return None  # e.g. a virtualisation manager

    for e in topology.edges:
        a, b = place(e.source), place(e.target)
        if a is None or b is None or a == b:
            continue
        for link in e.links:
            # FC ISLs and Ethernet (e.g. the management port) between the same switches are
            # different cables: each goes on the edge of its kind.
            de = edge(a, b, "fc" if "fc" in link.protocols else "ethernet")
            sp, tp = link.source_port, link.target_port
            if de.source != a:
                sp, tp = tp, sp
            de.links.append(
                DcLink(
                    sp,
                    tp,
                    "+".join(sorted(link.protocols)).upper(),
                    "ok" if link.confirmed else "one-end",
                )
            )

    # --- host to switch, host to SAN switch, cluster to array ---------------------------
    stores = {
        (s.device_id, s.name): s
        for s in await db.scalars(select(ComputeDatastore))
        if s.device_id in in_site
    }
    for c in await connections.build(db):
        host_nid = host_node.get((c.manager_id, c.source))
        if host_nid is not None and c.kind in ("network", "san", "iscsi"):
            _annotate_port(nodes[host_nid], c)
        if c.target_device_id is None or c.status not in ("matched", "down"):
            continue
        target = nodes.get(device_key(c.target_device_id))
        if target is None:
            continue
        status = "down" if c.status == "down" else "ok"
        if c.kind in ("network", "san"):
            source = host_nid
            if source is None:
                continue
            kind = "fc" if c.kind == "san" else "iscsi" if "iscsi" in c.roles else "ethernet"
            seen_by_switch = _take_same_cable(
                edges, source, target.id, c.source_port, c.target_port
            )
            de = edge(source, target.id, kind)
            host_first = de.source == source
            de.links.append(
                DcLink(
                    c.source_port if host_first else c.target_port,
                    c.target_port if host_first else c.source_port,
                    " · ".join(
                        x
                        for x in (
                            c.source_detail,
                            seen_by_switch,
                            "found in the switch's MAC table" if c.via == ["mac-table"] else None,
                        )
                        if x
                    )
                    or None,
                    status,
                    vlans=list(c.vlans),
                    roles=list(c.roles),
                    switch_vlans=switch_vlans(c.switch_port),
                    issues=list(c.issues),
                )
            )
        elif c.kind == "iscsi":
            # The host's iSCSI sessions to the array: from its cluster, like the datastores.
            if host_nid is None or nodes[host_nid].group not in groups:
                continue
            gid = nodes[host_nid].group
            de = edge(gid, target.id, "storage")
            link = DcLink(
                f"{c.source} {c.source_port}",
                f"{c.target_detail}:{c.target_port}" if c.target_detail else c.source_detail,
                f"iSCSI {c.source_detail}",
                status,
                roles=["iscsi"],
            )
            if de.source != gid:
                link.source_port, link.target_port = link.target_port, link.source_port
            de.links.append(link)
        else:
            ds = stores.get((c.manager_id, c.source))
            if ds is None:
                continue
            gids = {
                nodes[host_node[(c.manager_id, h)]].group
                for h in ds.hosts or ()
                if (c.manager_id, h) in host_node
            } or {f"cluster:{c.manager_id}:"}
            for gid in gids:
                if gid not in groups:
                    continue
                de = edge(gid, target.id, "storage")
                link = DcLink(
                    c.source,
                    f"{c.target_detail}:{c.target_port}" if c.target_detail else c.target_port,
                    (c.source_port or "").upper() or None,
                    status,
                )
                if de.source != gid:
                    link.source_port, link.target_port = link.target_port, link.source_port
                de.links.append(link)

    # --- storage array target ports to the SAN switches ---------------------------------
    arrays = [n for n in nodes.values() if n.layer == "storage" and n.device_id]
    by_wwpn: dict[str, tuple[DcNode, dict]] = {}  # array FC target ports (ONTAP FC LIFs)
    for svm in await db.scalars(select(StorageSvm)):
        array = nodes.get(device_key(svm.device_id))
        for lif in svm.interfaces or ():
            if array is not None and lif.get("kind") == "fc" and lif.get("wwpn"):
                by_wwpn[lif["wwpn"]] = (array, lif)
    fabric_names = {f.key: f.name for f in await fabrics(db)}
    for login in await db.scalars(select(SanLogin)):
        if "target" not in (login.kind or "") or login.device_id not in in_site:
            continue
        switch = nodes.get(device_key(login.device_id))
        if switch is None:
            continue
        name = SUFFIX.sub("", login.alias) if login.alias else (login.symbolic or "")
        key = short_name(name) or ""
        found = by_wwpn.get(login.wwpn or "")
        array = (
            found[0]
            if found
            else next(
                (
                    a
                    for a in arrays
                    if key
                    and (
                        short_name(a.label) == key
                        or key.startswith(short_name(a.label) or "\0")
                        or (short_name(a.label) or "").startswith(key)
                    )
                ),
                None,
            )
        )
        if array is None:
            continue
        de = edge(switch.id, array.id, "fc")
        fabric = fabric_names.get(fabric_key(login.fabric, login.device_id))
        if found:
            # The array's own name for the port (node and port, e.g. ontap-01 0e) and the LIF.
            lif = found[1]
            array_port = " ".join(x for x in (lif.get("node"), lif.get("port")) if x) or login.wwpn
            # ONTAP: the LIF's name; HPE arrays have no LIFs (their names are node:port).
            lif_name = f"LIF {lif.get('name')}" if lif.get("lif", True) else None
            detail = [f"fabric {fabric}" if fabric else None, lif_name, login.wwpn]
        else:
            array_port, detail = login.wwpn, [f"fabric {fabric}" if fabric else None]
        link = DcLink(login.port, array_port, " · ".join(x for x in detail if x) or None)
        if de.source != switch.id:
            link.source_port, link.target_port = link.target_port, link.source_port
        de.links.append(link)

    # --- the SAN switches' fabrics, as groups -------------------------------------------
    for f in await fabrics(db):
        members = [
            device_key(s["device_id"])
            for s in f.switches
            if device_key(s["device_id"]) in nodes
            and nodes[device_key(s["device_id"])].group is None
        ]
        if not members:
            continue
        gid = f"fabric:{f.key}"
        groups[gid] = DcGroup(gid, "san", f"Fabric {f.name}", "fabric", detail=f.key)
        for m in members:
            nodes[m].group = gid
            groups[gid].status = _worse(groups[gid].status, nodes[m].status)

    # Unmanaged neighbours with no link left (e.g. only seen by a host) are left out; those
    # only SAN switches see (the other switch of an ISL) belong in the SAN band.
    linked = {x for e in edges.values() for x in (e.source, e.target)}
    for n in nodes.values():
        if n.kind != "external":
            continue
        peers = [
            nodes.get(e.target if e.source == n.id else e.source)
            for e in edges.values()
            if n.id in (e.source, e.target)
        ]
        if peers and all(p is not None and p.layer == "san" for p in peers):
            n.layer = "san"
    for nid in [k for k, n in nodes.items() if n.kind == "external" and k not in linked]:
        del nodes[nid]

    placed: dict[str, DcNode | DcGroup] = {**nodes, **groups}
    for p in await db.scalars(
        select(TopologyPosition).where(
            TopologyPosition.key.in_([POSITION_PREFIX + k for k in placed])
        )
    ):
        item = placed[p.key[len(POSITION_PREFIX) :]]
        item.x, item.y = p.x, p.y

    counts: dict[str, int] = defaultdict(int)
    for n in nodes.values():
        counts[n.layer] += 1
    counts["vms"] = sum(h.vm_count for h in hosts)
    counts["links"] = sum(len(e.links) for e in edges.values())
    return Datacenter(
        nodes=sorted(nodes.values(), key=lambda n: (LAYERS.index(n.layer), n.group or "", n.label)),
        groups=sorted(groups.values(), key=lambda g: (LAYERS.index(g.layer), g.label)),
        edges=list(edges.values()),
        sites=sites,
        counts=dict(counts),
    )
