"""Is an ONTAP cluster in a state to be updated? Read-only checks through the REST API.

    python -m app.storage.readiness HOST [--port 443] [--user admin] [--insecure]

(password from ONTAP_PASSWORD, or asked for). Exit code 0: no errors; 1: errors; 2: the
array could not be read.

Areas: cluster nodes, HA (storage failover, takeover / giveback, interconnect, service
processor), aggregates (online, at home), volumes and LUNs, disks, network (LIFs up and
at home, NAS LIFs able to fail over to the HA partner, ports), SAN paths (every initiator
of a mapped igroup logged in through both nodes of the HA pair that owns its LUNs), SMB
continuous availability, SnapMirror, recent EMS emergencies and alerts, AutoSupport.

The array sees the host's paths, not its multipathing: the hosts' MPIO (multipath -ll,
mpclaim, esxcli) is still checked on the hosts. ONTAP's own update checks
(validate_only) run as well in the update job, once the package is on the cluster.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import getpass
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.storage.base import StorageError
from app.storage.ontap import OntapDriver, _get, release_of

OK, INFO, WARNING, ERROR = "ok", "info", "warning", "error"
# States of /api/cluster/software while an update is under way or stopped half-way.
UPDATE_RUNNING_STATES = (
    "in_progress",
    "pause_pending",
    "cancel_pending",
    "paused_by_user",
    "paused_on_error",
)
TAKEOVER_OK = (None, "not_attempted")
GIVEBACK_OK = (None, "nothing_to_giveback", "not_attempted")
SHOWN = 5  # names listed in one finding before "and N more"
HOST_MPIO = (
    "the array sees the host's sessions, not its multipathing: on each host check that every "
    "path is active (Linux multipath -ll, Windows mpclaim -s -d, ESXi esxcli storage nmp "
    "device list) and the settings of the NetApp Host Utilities"
)


@dataclass
class Check:
    area: str
    status: str
    detail: str


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    @property
    def errors(self) -> list[Check]:
        return [c for c in self.checks if c.status == ERROR]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if c.status == WARNING]

    @property
    def ready(self) -> bool:
        return not self.errors

    def summary(self) -> str:
        if self.errors:
            return f"{len(self.errors)} error(s), {len(self.warnings)} warning(s)"
        if self.warnings:
            return f"no errors, {len(self.warnings)} warning(s)"
        return "no errors or warnings"

    def text(self, indent: str = "  ") -> str:
        return "".join(f"{indent}[{c.status}] {c.area}: {c.detail}\n" for c in self.checks)


def _names(items: list[str]) -> str:
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


class Context:
    """Reads each collection once and keeps what the checks share."""

    def __init__(self, driver: OntapDriver, fabrics: dict[str, set[str]] | None = None):
        self.driver = driver
        # WWPN -> fabrics it is logged in to, from the discovered FC switches (None: not
        # known, the fabric check is skipped).
        self.fabrics = fabrics
        self._cache: dict[tuple, list[dict]] = {}
        self.partners: dict[str, set[str]] = {}
        self.lif_node: dict[tuple[str | None, str], str | None] = {}
        self.nodes: list[dict] = []

    async def records(self, path: str, fields: str, **params: Any) -> list[dict]:
        key = (path, fields, tuple(sorted(params.items())))
        if key not in self._cache:
            self._cache[key] = await self.driver.records(path, fields, **params)
        return self._cache[key]

    def ha_group(self, node: str | None) -> set[str]:
        """The node and its HA partner(s)."""
        if node is None:
            return set()
        return {node, *self.partners.get(node, set())}


# --- the checks ----------------------------------------------------------------------------


async def check_cluster(ctx: Context) -> list[Check]:
    area = "Cluster"
    ctx.nodes = await ctx.records(
        "/api/cluster/nodes", "name,state,membership,version,ha,service_processor.state"
    )
    out: list[Check] = []
    for n in ctx.nodes:
        if n.get("state") not in (None, "up"):
            out.append(Check(area, ERROR, f"node {n.get('name')} is {n.get('state')}"))
        if n.get("membership") not in (None, "member"):
            out.append(Check(area, ERROR, f"node {n.get('name')} is {n.get('membership')}"))
    versions = sorted({release_of(n.get("version")) or "?" for n in ctx.nodes})
    if len(versions) > 1:
        by_node = ", ".join(f"{n.get('name')} {release_of(n.get('version'))}" for n in ctx.nodes)
        out.append(
            Check(
                area,
                WARNING,
                f"the nodes run different versions ({by_node}): finish or "
                "roll back the previous update first",
            )
        )
    if len(ctx.nodes) == 1:
        out.append(
            Check(
                area,
                WARNING,
                "single-node cluster: the update reboots the only node and "
                "stops data access; plan an outage",
            )
        )
    software = await ctx.driver.request(
        "GET", "/api/cluster/software", params={"fields": "state,version"}
    )
    if software.get("state") in UPDATE_RUNNING_STATES:
        out.append(Check(area, ERROR, f"an ONTAP update is {software.get('state')} on the cluster"))
    if not out:
        out.append(
            Check(
                area,
                OK,
                f"{_plural(len(ctx.nodes), 'node')} up and in the cluster, "
                f"all on {versions[0] if versions else '?'}; no update under way",
            )
        )
    return out


async def check_ha(ctx: Context) -> list[Check]:
    area = "HA"
    out: list[Check] = []
    for n in ctx.nodes:
        name = n.get("name") or "?"
        ha = n.get("ha") or {}
        ctx.partners[name] = {p.get("name") for p in ha.get("partners") or [] if p.get("name")}
        if len(ctx.nodes) < 2:
            continue
        if ha.get("enabled") is False:
            out.append(Check(area, ERROR, f"{name}: storage failover is disabled"))
        if ha and not ctx.partners[name]:
            out.append(Check(area, ERROR, f"{name}: no HA partner"))
        takeover = _get(ha, "takeover.state")
        failure = _get(ha, "takeover.failure.message")
        if takeover in ("in_takeover", "in_progress"):
            out.append(
                Check(
                    area,
                    ERROR,
                    f"{name} has taken over its partner ({takeover}): do the giveback first",
                )
            )
        elif takeover not in TAKEOVER_OK:
            out.append(
                Check(
                    area,
                    ERROR,
                    f"{name}: takeover {takeover.replace('_', ' ')}"
                    + (f": {failure}" if failure else ""),
                )
            )
        giveback = _get(ha, "giveback.state")
        if giveback not in GIVEBACK_OK:
            message = _get(ha, "giveback.failure.message")
            out.append(
                Check(
                    area,
                    ERROR,
                    f"{name}: giveback {giveback.replace('_', ' ')}"
                    + (f": {message}" if message else ""),
                )
            )
        interconnect = _get(ha, "interconnect.state")
        if interconnect not in (None, "up"):
            out.append(Check(area, ERROR, f"{name}: HA interconnect {interconnect}"))
        for port in ha.get("ports") or []:
            if port.get("state") not in (None, "active", "up"):
                out.append(
                    Check(
                        area, WARNING, f"{name}: HA port {port.get('number')} {port.get('state')}"
                    )
                )
        sp = _get(n, "service_processor.state")
        if sp not in (None, "online"):
            out.append(
                Check(
                    area,
                    WARNING,
                    f"{name}: service processor {sp}: no console access if "
                    "the node does not come back",
                )
            )
    if len(ctx.nodes) >= 2 and not out:
        pairs = sorted({" + ".join(sorted(ctx.ha_group(n))) for n in ctx.partners})
        out.append(
            Check(
                area,
                OK,
                f"storage failover enabled ({'; '.join(pairs)}); takeover "
                "possible, no takeover or giveback pending, interconnect up",
            )
        )
    return out


async def check_aggregates(ctx: Context) -> list[Check]:
    area = "Aggregates"
    aggregates = await ctx.records("/api/storage/aggregates", "name,state,node.name,home_node.name")
    out: list[Check] = []
    for a in aggregates:
        if a.get("state") != "online":
            out.append(Check(area, ERROR, f"{a.get('name')} is {a.get('state')}"))
        node, home = _get(a, "node.name"), _get(a, "home_node.name")
        if node and home and node != home:
            out.append(
                Check(
                    area,
                    ERROR,
                    f"{a.get('name')} is on {node}, its home is {home}: the "
                    "giveback is not complete",
                )
            )
    if not out:
        out.append(Check(area, OK, f"{_plural(len(aggregates), 'aggregate')} online and at home"))
    return out


async def check_volumes(ctx: Context) -> list[Check]:
    area = "Volumes and LUNs"
    volumes = await ctx.records("/api/storage/volumes", "name,svm.name,state")
    luns = await ctx.records("/api/storage/luns", "name,svm.name,status.state")
    out: list[Check] = []
    broken = [
        f"{_get(v, 'svm.name')}:{v.get('name')} ({v.get('state')})"
        for v in volumes
        if v.get("state") in ("error", "mixed")
    ]
    if broken:
        out.append(Check(area, ERROR, f"volume(s) in error: {_names(broken)}"))
    offline = [
        f"{_get(v, 'svm.name')}:{v.get('name')}"
        for v in volumes
        if v.get("state") in ("offline", "restricted")
    ]
    if offline:
        out.append(
            Check(
                area,
                WARNING,
                f"{_plural(len(offline), 'volume')} offline or restricted: "
                f"{_names(offline)} (expected?)",
            )
        )
    down = [
        f"{_get(lun, 'svm.name')}:{lun.get('name')}"
        for lun in luns
        if _get(lun, "status.state") not in (None, "online")
    ]
    if down:
        out.append(Check(area, WARNING, f"{_plural(len(down), 'LUN')} not online: {_names(down)}"))
    if not out:
        out.append(
            Check(
                area,
                OK,
                f"{_plural(len(volumes), 'volume')} and {_plural(len(luns), 'LUN')} online",
            )
        )
    return out


async def check_disks(ctx: Context) -> list[Check]:
    area = "Disks"
    disks = await ctx.records("/api/storage/disks", "name,state,node.name")
    states = Counter(d.get("state") for d in disks)
    out: list[Check] = []
    busy = [
        f"{d.get('name')} ({d.get('state')})"
        for d in disks
        if d.get("state") in ("reconstructing", "copy")
    ]
    if busy:
        out.append(
            Check(
                area,
                ERROR,
                f"RAID reconstruction or copy under way: {_names(busy)}; wait for it to finish",
            )
        )
    broken = [d.get("name") or "?" for d in disks if d.get("state") in ("broken", "pending")]
    if broken:
        out.append(
            Check(
                area,
                WARNING,
                f"{_plural(len(broken), 'failed disk')}: {_names(broken)}; "
                "replace before the update",
            )
        )
    if not out:
        out.append(
            Check(
                area,
                OK,
                f"{_plural(len(disks), 'disk')}, none failed or rebuilding"
                + (f" ({states.get('spare', 0)} spare)" if disks else ""),
            )
        )
    return out


def _lif_kind(lif: dict) -> str:
    policy = (_get(lif, "service_policy.name") or "").lower()
    if any(word in policy for word in ("block", "iscsi", "nvme", "san")):
        return "san"
    if any(word in policy for word in ("management", "mgmt", "intercluster", "route", "cluster")):
        return "other"
    return "nas" if lif.get("scope") == "svm" else "other"


async def check_network(ctx: Context) -> list[Check]:
    area = "Network"
    lifs = await ctx.records(
        "/api/network/ip/interfaces",
        "name,svm.name,scope,state,enabled,ip.address,location,service_policy.name",
    )
    ports = await ctx.records(
        "/api/network/ethernet/ports", "name,node.name,state,enabled,broadcast_domain.name"
    )
    try:
        fc = await ctx.records("/api/network/fc/interfaces", "name,svm.name,state,enabled,location")
    except StorageError:
        fc = []  # no FC on the cluster
    for lif in [*lifs, *fc]:
        ctx.lif_node[(_get(lif, "svm.name"), lif.get("name") or "")] = _get(
            lif, "location.node.name"
        )
    up_in_domain: dict[str, set[str]] = defaultdict(set)
    domain_of: dict[tuple[str, str], str] = {}
    for p in ports:
        domain = _get(p, "broadcast_domain.name")
        if domain:
            domain_of[(_get(p, "node.name"), p.get("name"))] = domain
            if p.get("state") == "up":
                up_in_domain[domain].add(_get(p, "node.name"))

    out: list[Check] = []
    down = [
        f"{_get(lif, 'svm.name') or 'cluster'}:{lif.get('name')}"
        for lif in [*lifs, *fc]
        if lif.get("enabled") is not False and lif.get("state") not in (None, "up")
    ]
    if down:
        out.append(Check(area, ERROR, f"{_plural(len(down), 'LIF')} down: {_names(down)}"))
    away = [
        f"{lif.get('name')} on {_get(lif, 'location.node.name')}:{_get(lif, 'location.port.name')}"
        f" (home {_get(lif, 'location.home_node.name')}:{_get(lif, 'location.home_port.name')})"
        for lif in [*lifs, *fc]
        if _get(lif, "location.is_home") is False
    ]
    if away:
        out.append(
            Check(
                area,
                WARNING,
                f"{_plural(len(away), 'LIF')} not on the home port: "
                f"{_names(away)}; revert them (network interface revert)",
            )
        )
    no_failover, stranded = [], []
    for lif in lifs:
        if _lif_kind(lif) != "nas" or lif.get("enabled") is False:
            continue
        name = f"{_get(lif, 'svm.name')}:{lif.get('name')}"
        if _get(lif, "location.failover") in ("home_port_only", "disabled"):
            no_failover.append(name)
            continue
        home = _get(lif, "location.home_node.name")
        domain = domain_of.get((home, _get(lif, "location.home_port.name")))
        partners = ctx.partners.get(home) or set()
        if domain and partners and not partners & up_in_domain[domain]:
            stranded.append(f"{name} (broadcast domain {domain})")
    if no_failover:
        out.append(
            Check(
                area,
                WARNING,
                f"NAS LIF(s) that do not fail over: {_names(no_failover)}; "
                "their clients lose access while the home node reboots",
            )
        )
    if stranded:
        out.append(
            Check(
                area,
                ERROR,
                f"NAS LIF(s) with no port up on the HA partner in their "
                f"broadcast domain: {_names(stranded)}; clients lose access during takeover",
            )
        )
    ports_down = [
        f"{_get(p, 'node.name')}:{p.get('name')}"
        for p in ports
        if _get(p, "broadcast_domain.name")
        and p.get("enabled") is not False
        and p.get("state") not in (None, "up")
    ]
    cluster_down = [
        f"{_get(p, 'node.name')}:{p.get('name')}"
        for p in ports
        if _get(p, "broadcast_domain.name") == "Cluster" and p.get("state") not in (None, "up")
    ]
    if cluster_down:
        out.append(Check(area, ERROR, f"cluster port(s) down: {_names(cluster_down)}"))
    elif ports_down:
        out.append(
            Check(
                area,
                WARNING,
                f"{_plural(len(ports_down), 'port')} in a broadcast domain "
                f"down: {_names(ports_down)}",
            )
        )
    if not out:
        nas = sum(1 for lif in lifs if _lif_kind(lif) == "nas")
        out.append(
            Check(
                area,
                OK,
                f"{_plural(len(lifs) + len(fc), 'LIF')} up and at home; "
                f"{_plural(nas, 'NAS LIF')} can fail over to the HA partner; ports up",
            )
        )
    return out


async def _lun_nodes(ctx: Context, maps: list[dict]) -> dict[tuple[str | None, str], str | None]:
    """(svm, LUN) -> node that owns it: from the map, else LUN -> volume -> aggregate."""
    nodes: dict[tuple[str | None, str], str | None] = {}
    missing = False
    for m in maps:
        key = (_get(m, "svm.name"), _get(m, "lun.name"))
        nodes[key] = _get(m, "lun.node.name")
        missing |= nodes[key] is None
    if missing:
        luns = await ctx.records("/api/storage/luns", "name,svm.name,location.volume.name")
        volumes = await ctx.records("/api/storage/volumes", "name,svm.name,aggregates.name")
        aggregates = await ctx.records("/api/storage/aggregates", "name,node.name")
        aggr_node = {a.get("name"): _get(a, "node.name") for a in aggregates}
        vol_node = {
            (_get(v, "svm.name"), v.get("name")): aggr_node.get(
                ((v.get("aggregates") or [{}])[0]).get("name")
            )
            for v in volumes
        }
        for lun in luns:
            key = (_get(lun, "svm.name"), lun.get("name"))
            if key in nodes and nodes[key] is None:
                nodes[key] = vol_node.get((key[0], _get(lun, "location.volume.name")))
    return nodes


async def check_san_paths(ctx: Context) -> list[Check]:
    area = "SAN paths"
    maps = await ctx.records(
        "/api/protocols/san/lun-maps", "svm.name,lun.name,lun.node.name,igroup.name"
    )
    if not maps:
        return [Check(area, INFO, "no LUN is mapped")]
    igroups = await ctx.records(
        "/api/protocols/san/igroups", "name,svm.name,protocol,initiators.name"
    )
    lun_node = await _lun_nodes(ctx, maps)
    owners: dict[tuple[str | None, str], set[str]] = defaultdict(set)
    for m in maps:
        node = lun_node.get((_get(m, "svm.name"), _get(m, "lun.name")))
        if node:
            owners[(_get(m, "svm.name"), _get(m, "igroup.name"))].add(node)

    protocols = {g.get("protocol") or "mixed" for g in igroups}
    paths: dict[tuple[str | None, str], list[str | None]] = defaultdict(list)
    if protocols & {"iscsi", "mixed"}:
        sessions = await ctx.records(
            "/api/protocols/san/iscsi/sessions", "svm.name,initiator.name,connections"
        )
        for s in sessions:
            svm = _get(s, "svm.name")
            for conn in s.get("connections") or []:
                lif = _get(conn, "interface.name")
                paths[(svm, (_get(s, "initiator.name") or "").lower())].append(
                    ctx.lif_node.get((svm, lif or ""))
                )
    if protocols & {"fcp", "mixed"}:
        try:
            logins = await ctx.records(
                "/api/network/fc/logins", "svm.name,initiator.wwpn,interface.name"
            )
        except StorageError:
            logins = []
        for login in logins:
            svm = _get(login, "svm.name")
            paths[(svm, (_get(login, "initiator.wwpn") or "").lower())].append(
                ctx.lif_node.get((svm, _get(login, "interface.name") or ""))
            )

    out: list[Check] = []
    good: list[str] = []
    for g in igroups:
        svm, group = _get(g, "svm.name"), g.get("name") or "?"
        if (svm, group) not in owners:
            continue  # no LUN mapped to it
        needed: set[str] = set()
        for node in owners[(svm, group)]:
            needed |= ctx.ha_group(node)
        for initiator in g.get("initiators") or []:
            name = initiator.get("name") or "?"
            seen = Counter(n for n in paths.get((svm, name.lower()), []) if n)
            label = f"{name} ({svm}/{group})"
            if not seen:
                out.append(
                    Check(
                        area,
                        WARNING,
                        f"{label}: no session or login; host off, or its "
                        "paths are down: check it before the update",
                    )
                )
                continue
            through = ", ".join(f"{node} ×{count}" for node, count in sorted(seen.items()))
            missing = sorted(needed - set(seen))
            if missing:
                out.append(
                    Check(
                        area,
                        ERROR,
                        f"{label}: paths only through {through}, none through "
                        f"{', '.join(missing)}: the host loses its LUNs during the takeover",
                    )
                )
            elif min(seen[n] for n in needed) < 2:
                out.append(
                    Check(
                        area,
                        WARNING,
                        f"{label}: {through}; one path to a node, no redundancy "
                        "if a path fails during the update",
                    )
                )
            else:
                good.append(f"{label}: {through}")
    if good:
        out.append(
            Check(
                area,
                OK,
                f"{_plural(len(good), 'initiator')} with paths through both nodes "
                f"of the HA pair: {_names(good)}",
            )
        )
    out.append(Check(area, INFO, HOST_MPIO))
    return out


async def check_fabrics(ctx: Context) -> list[Check]:
    """FC hosts and array ports in both fabrics, as the discovered FC switches see them."""
    area = "SAN fabrics"
    if ctx.fabrics is None:
        return []
    igroups = [
        g
        for g in await ctx.records(
            "/api/protocols/san/igroups", "name,svm.name,protocol,initiators.name"
        )
        if g.get("protocol") in ("fcp", "mixed")
    ]
    maps = await ctx.records(
        "/api/protocols/san/lun-maps", "svm.name,lun.name,lun.node.name,igroup.name"
    )
    mapped = {(_get(m, "svm.name"), _get(m, "igroup.name")) for m in maps}
    lifs = await ctx.records(
        "/api/network/fc/interfaces", "name,svm.name,wwpn,location.home_node.name,state"
    )
    if not lifs and not any((_get(g, "svm.name"), g.get("name")) in mapped for g in igroups):
        return []
    if not ctx.fabrics:
        return [
            Check(
                area,
                INFO,
                "no FC switch discovered: add the Brocade / Cisco MDS switches with an SSH "
                "credential to check that hosts and array reach both fabrics",
            )
        ]
    out: list[Check] = []
    by_node: dict[str, set[str]] = defaultdict(set)
    for lif in lifs:
        node = _get(lif, "location.home_node.name") or "?"
        by_node[node] |= ctx.fabrics.get((lif.get("wwpn") or "").lower(), set())
    for node, names in sorted(by_node.items()):
        if len(names) == 1:
            out.append(
                Check(
                    area,
                    WARNING,
                    f"the FC ports of node {node} reach only fabric {next(iter(names))}",
                )
            )
        elif not names:
            out.append(
                Check(area, INFO, f"the FC ports of node {node} are not seen by any known switch")
            )
    good, unseen = [], []
    for g in igroups:
        svm, group = _get(g, "svm.name"), g.get("name") or "?"
        if (svm, group) not in mapped:
            continue
        names: set[str] = set()
        for initiator in g.get("initiators") or []:
            names |= ctx.fabrics.get((initiator.get("name") or "").lower(), set())
        label = f"{svm}/{group}"
        if not names:
            unseen.append(label)
        elif len(names) == 1:
            out.append(
                Check(
                    area,
                    WARNING,
                    f"{label}: its initiators reach only fabric {next(iter(names))}; "
                    "a fabric failure or a switch update cuts the host off",
                )
            )
        else:
            good.append(f"{label} ({', '.join(sorted(names))})")
    if unseen:
        out.append(
            Check(area, INFO, f"igroups not seen by any known switch: {_names(sorted(unseen))}")
        )
    if good:
        out.append(
            Check(
                area,
                OK,
                f"{_plural(len(good), 'igroup')} in two fabrics: {_names(good)}",
            )
        )
    return out


async def check_smb(ctx: Context) -> list[Check]:
    area = "SMB"
    svms = await ctx.records("/api/svm/svms", "name,cifs.enabled")
    if not any(_get(s, "cifs.enabled") for s in svms):
        return []
    sessions = await ctx.records(
        "/api/protocols/cifs/sessions", "svm.name,client_ip,continuous_availability"
    )
    plain = [s for s in sessions if s.get("continuous_availability") not in ("available",)]
    if plain:
        clients = sorted({s.get("client_ip") or "?" for s in plain})
        return [
            Check(
                area,
                WARNING,
                f"{_plural(len(plain), 'SMB session')} without continuous "
                f"availability ({_names(clients)}): a short disconnection at each takeover "
                "and giveback; warn the users or plan the update out of hours",
            )
        ]
    return [
        Check(
            area,
            OK,
            f"{_plural(len(sessions), 'SMB session')}, none without continuous availability",
        )
    ]


async def check_snapmirror(ctx: Context) -> list[Check]:
    area = "SnapMirror"
    relations = await ctx.records(
        "/api/snapmirror/relationships",
        "source.path,destination.path,state,healthy,unhealthy_reason,transfer.state",
    )
    if not relations:
        return []
    out: list[Check] = []
    unhealthy = [f"{_get(r, 'destination.path')}" for r in relations if r.get("healthy") is False]
    if unhealthy:
        out.append(
            Check(
                area,
                WARNING,
                f"{_plural(len(unhealthy), 'unhealthy relationship')}: {_names(unhealthy)}",
            )
        )
    moving = [
        f"{_get(r, 'destination.path')}"
        for r in relations
        if _get(r, "transfer.state") in ("transferring", "queued", "finalizing", "preparing")
    ]
    if moving:
        out.append(
            Check(
                area,
                WARNING,
                f"transfer(s) under way: {_names(moving)}; let them finish or quiesce them",
            )
        )
    if not out:
        out.append(Check(area, OK, f"{_plural(len(relations), 'relationship')} healthy, idle"))
    out.append(
        Check(
            area,
            INFO,
            "with SnapMirror, update the destination clusters before the sources, "
            "and check the version compatibility of the peers",
        )
    )
    return out


async def check_events(ctx: Context) -> list[Check]:
    area = "Events"
    since = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    events = await ctx.records(
        "/api/support/ems/events",
        "time,node.name,message.name,message.severity",
        **{"message.severity": "emergency|alert", "time": f">{since}"},
    )
    if not events:
        return [Check(area, OK, "no emergency or alert event in the last 24 h")]
    counts = Counter(f"{_get(e, 'message.name')}" for e in events)
    listed = [f"{name} ×{n}" for name, n in counts.most_common()]
    return [
        Check(
            area,
            WARNING,
            f"{_plural(len(events), 'emergency/alert event')} in the last 24 h: {_names(listed)}",
        )
    ]


async def check_autosupport(ctx: Context) -> list[Check]:
    area = "AutoSupport"
    asup = await ctx.driver.request("GET", "/api/support/autosupport", params={"fields": "enabled"})
    if asup.get("enabled") is False:
        return [
            Check(
                area,
                WARNING,
                "AutoSupport is off: NetApp support has no data if something "
                "goes wrong; turn it on and send one before the update",
            )
        ]
    return [Check(area, OK, "AutoSupport on")]


CHECKS: tuple[Callable[[Context], Awaitable[list[Check]]], ...] = (
    check_cluster,
    check_ha,
    check_aggregates,
    check_volumes,
    check_disks,
    check_network,
    check_san_paths,
    check_fabrics,
    check_smb,
    check_snapmirror,
    check_events,
    check_autosupport,
)
AREAS = {
    check_cluster: "Cluster",
    check_ha: "HA",
    check_aggregates: "Aggregates",
    check_volumes: "Volumes and LUNs",
    check_disks: "Disks",
    check_network: "Network",
    check_san_paths: "SAN paths",
    check_fabrics: "SAN fabrics",
    check_smb: "SMB",
    check_snapmirror: "SnapMirror",
    check_events: "Events",
    check_autosupport: "AutoSupport",
}
# Without these the other checks mean little: a failure to read them is an error.
ESSENTIAL = (check_cluster, check_ha, check_aggregates, check_network, check_san_paths)


async def check_readiness(
    driver: OntapDriver, fabrics: dict[str, set[str]] | None = None
) -> Report:
    ctx = Context(driver, fabrics)
    report = Report()
    for check in CHECKS:
        try:
            report.checks.extend(await check(ctx))
        except StorageError as exc:
            if "refused the login" in str(exc) or check is check_cluster:
                raise
            status = ERROR if check in ESSENTIAL else WARNING
            report.checks.append(Check(AREAS[check], status, f"could not be checked: {exc}"))
    return report


# --- command line --------------------------------------------------------------------------


async def _main(args: argparse.Namespace, password: str) -> int:
    driver = OntapDriver(args.host, args.port, args.user, password, not args.insecure, 60)
    async with driver:
        try:
            report = await check_readiness(driver)
        except StorageError as exc:
            print(f"{args.host}: {exc}", file=sys.stderr)
            return 2
    print(f"ONTAP update readiness of {args.host}\n")
    print(report.text(), end="")
    print(f"\n{'READY' if report.ready else 'NOT READY'}: {report.summary()}")
    return 0 if report.ready else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only checks of an ONTAP cluster before an update."
    )
    parser.add_argument("host", help="cluster management address")
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--insecure", action="store_true", help="do not verify the TLS certificate")
    args = parser.parse_args(argv)
    password = os.environ.get("ONTAP_PASSWORD") or getpass.getpass(f"{args.user}@{args.host}: ")
    return asyncio.run(_main(args, password))


if __name__ == "__main__":
    sys.exit(main())
