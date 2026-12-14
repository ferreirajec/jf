"""Is an HPE array in a state to be updated? Read-only checks through the array's API, with
the same report (app.storage.readiness.Report) as the ONTAP checks.

    python -m app.storage.hpe_readiness nimble|wsapi HOST [--port N] [--user U] [--insecure]

(password from HPE_PASSWORD, or asked for). Exit code 0: no errors; 1: errors; 2: the
array could not be read.

NimbleOS (HPE Alletra 5000 / 6000, Nimble): the group and its arrays (reachable, no update
or download already running), controllers (one active and one standby per array: the
update restarts them one at a time and fails over), controller and shelf hardware, pools,
volumes, data ports on both controllers, FC host logins through both controllers, SAN
fabrics, open alarms.

WSAPI (HPE Alletra Storage MP B10000, Alletra 9000, Primera, 3PAR): every node online,
host ports ready and their persistent-port partners on the other node of the pair, CPGs,
volumes, host paths through both nodes of a pair, SAN fabrics. The OS of these arrays is
updated through the Service Processor / SSMC or DSCC, not through the WSAPI: the checks
tell whether the array is ready, before and after.

The array sees the host's paths, not its multipathing: the hosts' MPIO is still checked on
the hosts.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from app.compute.base import norm_wwn
from app.storage.base import StorageError
from app.storage.hpe_common import in_subnet
from app.storage.hpe_nimble import NimbleDriver
from app.storage.hpe_wsapi import (
    CPG_STATE,
    FC,
    FCOE,
    HOST_PORT,
    ISCSI,
    PORT_READY,
    PORT_TARGET,
    VOLUME_STATE,
    WsapiDriver,
    nsp,
    system_volume,
)
from app.storage.readiness import ERROR, INFO, OK, WARNING, Check, Report, _names, _plural

POOL_FULL = 90  # percent used above which a pool is a warning
NIMBLE_IDLE_UPDATE = (None, "", "normal", "none", "completed", "done")
HPE_MPIO = (
    "the array sees the host's sessions, not its multipathing: on each host check that every "
    "path is active (Linux multipath -ll, Windows mpclaim -s -d or the Nimble Connection "
    "Manager, ESXi esxcli storage nmp device list) and HPE's recommended settings"
)
WSAPI_UPDATE = (
    "the OS of this array is updated through the Service Processor / SSMC (3PAR, Primera, "
    "Alletra 9000) or DSCC (Alletra MP), not through the WSAPI: run these checks before "
    "and after it"
)
_BAD = {"failed": ERROR, "critical": ERROR, "degraded": WARNING, "warning": WARNING}


def _hardware(area: str, who: str, item: dict, keys: tuple[tuple[str, str], ...]) -> list[Check]:
    out = []
    for label, key in keys:
        value = str(item.get(key) or "").lower()
        if value in _BAD:
            out.append(Check(area, _BAD[value], f"{who}: {label} {value}"))
    return out


def _fabric_checks(
    area: str,
    fabrics: dict[str, set[str]] | None,
    ports: dict[str, list[str]],
    hosts: dict[str, list[str]],
) -> list[Check]:
    """Array ports (by controller / node) and hosts (their WWPNs) in both fabrics, as the
    discovered FC switches see them."""
    if fabrics is None or (not ports and not hosts):
        return []
    if not fabrics:
        return [
            Check(
                area,
                INFO,
                "no FC switch discovered: add the Brocade / Cisco MDS switches with an SSH "
                "credential to check that hosts and array reach both fabrics",
            )
        ]
    out: list[Check] = []
    for name, wwpns in sorted(ports.items()):
        seen: set[str] = set()
        for w in wwpns:
            seen |= fabrics.get(w, set())
        if len(seen) == 1:
            out.append(
                Check(
                    area,
                    WARNING,
                    f"the FC ports of {name} reach only fabric {next(iter(seen))}",
                )
            )
        elif not seen:
            out.append(
                Check(area, INFO, f"the FC ports of {name} are not seen by any known switch")
            )
    good, unseen = [], []
    for label, wwpns in sorted(hosts.items()):
        seen = set()
        for w in wwpns:
            seen |= fabrics.get(w, set())
        if not seen:
            unseen.append(label)
        elif len(seen) == 1:
            out.append(
                Check(
                    area,
                    WARNING,
                    f"{label}: its initiators reach only fabric {next(iter(seen))}; "
                    "a fabric failure or a switch update cuts the host off",
                )
            )
        else:
            good.append(f"{label} ({', '.join(sorted(seen))})")
    if unseen:
        out.append(Check(area, INFO, f"hosts not seen by any known switch: {_names(unseen)}"))
    if good:
        out.append(Check(area, OK, f"{_plural(len(good), 'host')} in two fabrics: {_names(good)}"))
    return out


Checker = Callable[[Any], Awaitable[list[Check]]]


async def _run(ctx: Any, checks: tuple[Checker, ...], areas: dict, essential: tuple) -> Report:
    report = Report()
    for check in checks:
        try:
            report.checks.extend(await check(ctx))
        except StorageError as exc:
            if "refused the login" in str(exc) or check is checks[0]:
                raise
            status = ERROR if check in essential else WARNING
            report.checks.append(Check(areas[check], status, f"could not be checked: {exc}"))
    return report


# --- NimbleOS ------------------------------------------------------------------------------


class NimbleContext:
    def __init__(self, driver: NimbleDriver, fabrics: dict[str, set[str]] | None = None):
        self.driver = driver
        self.fabrics = fabrics
        self._cache: dict[str, list[dict]] = {}

    async def list(self, obj: str) -> list[dict]:
        if obj not in self._cache:
            self._cache[obj] = await self.driver.list(obj)
        return self._cache[obj]

    async def optional(self, obj: str) -> list[dict]:
        try:
            return await self.list(obj)
        except StorageError:
            return []

    async def mapped_groups(self) -> list[dict]:
        """Initiator groups with at least one volume (access control record)."""
        acrs = await self.list("access_control_records")
        names = {a.get("initiator_group_name") for a in acrs}
        return [g for g in await self.list("initiator_groups") if g.get("name") in names]

    async def fc_ports(self) -> dict[str, str]:
        """Array FC port WWPN -> "array ctrl X"."""
        out = {}
        for p in await self.optional("fibre_channel_interfaces"):
            wwpn = norm_wwn(p.get("wwpn"))
            if wwpn:
                out[wwpn] = _ctrl(p)
        return out


def _ctrl(item: dict) -> str:
    array = item.get("array_name") or item.get("array_name_or_serial")
    return f"{array + ' ' if array else ''}ctrl {item.get('controller_name') or item.get('name')}"


async def nimble_group(ctx: NimbleContext) -> list[Check]:
    area = "Group"
    groups = await ctx.list("groups")
    if not groups:
        raise StorageError("the array returned no group")
    group = groups[0]
    out: list[Check] = []
    state = group.get("update_state")
    if state not in NIMBLE_IDLE_UPDATE:
        progress = group.get("update_progress_msg")
        out.append(
            Check(
                area,
                ERROR,
                f"a software update is {state}"
                + (f" ({progress})" if progress else "")
                + ": finish or resume it on the array first",
            )
        )
    if group.get("update_downloading"):
        out.append(Check(area, WARNING, "a software download is under way"))
    arrays = await ctx.list("arrays")
    unreachable = [
        f"{a.get('name')} ({a.get('status')})"
        for a in arrays
        if a.get("status") not in (None, "reachable")
    ]
    if unreachable:
        out.append(Check(area, ERROR, f"array(s) not reachable: {', '.join(unreachable)}"))
    versions = {a.get("version") for a in arrays if a.get("version")}
    if len(versions) > 1:
        out.append(
            Check(
                area, WARNING, f"the arrays run different versions: {', '.join(sorted(versions))}"
            )
        )
    if not any(c.status == ERROR for c in out):
        out.append(
            Check(
                area,
                OK,
                f"{group.get('name')}: NimbleOS {group.get('version_current')}, "
                f"{_plural(len(arrays), 'array')}, no update running",
            )
        )
    return out


async def nimble_controllers(ctx: NimbleContext) -> list[Check]:
    area = "Controllers"
    controllers = await ctx.list("controllers")
    by_array: dict[str, list[dict]] = defaultdict(list)
    for c in controllers:
        by_array[c.get("array_name") or "?"].append(c)
    out: list[Check] = []
    good = []
    for array, items in sorted(by_array.items()):
        states = sorted(f"{c.get('name')} {c.get('state')}" for c in items)
        active = [c for c in items if c.get("state") == "active"]
        standby = [c for c in items if c.get("state") == "standby"]
        if len(active) != 1 or len(standby) != 1:
            out.append(
                Check(
                    area,
                    ERROR,
                    f"{array}: controllers {', '.join(states)}; the update restarts one "
                    "controller at a time and needs one active and one standby",
                )
            )
        else:
            good.append(f"{array} ({', '.join(states)})")
        for c in items:
            out.extend(
                _hardware(
                    area,
                    f"{array} ctrl {c.get('name')}",
                    c,
                    (
                        ("power", "power_status"),
                        ("fans", "fan_status"),
                        ("temperature", "temperature_status"),
                    ),
                )
            )
    if good:
        out.append(Check(area, OK, f"active / standby: {', '.join(good)}"))
    shelves = await ctx.optional("shelves")
    for s in shelves:
        out.extend(
            _hardware(
                "Shelves",
                f"{s.get('array_name') or ''} shelf {s.get('serial') or ''}".strip(),
                s,
                (
                    ("power", "psu_overall_status"),
                    ("fans", "fan_overall_status"),
                    ("temperature", "temp_overall_status"),
                ),
            )
        )
    return out


async def nimble_pools(ctx: NimbleContext) -> list[Check]:
    area = "Pools"
    out = []
    for p in await ctx.list("pools"):
        capacity, usage = p.get("capacity"), p.get("usage")
        if capacity and usage is not None:
            percent = 100 * usage / capacity
            if percent > POOL_FULL:
                out.append(Check(area, WARNING, f"{p.get('name')} is {percent:.0f}% full"))
    return out


async def nimble_volumes(ctx: NimbleContext) -> list[Check]:
    area = "Volumes"
    volumes = await ctx.list("volumes")
    offline_used = [
        v.get("name") for v in volumes if not v.get("online") and v.get("access_control_records")
    ]
    offline = [
        v.get("name")
        for v in volumes
        if not v.get("online") and not v.get("access_control_records")
    ]
    out = []
    if offline_used:
        out.append(
            Check(area, WARNING, f"offline, with host access: {_names(sorted(offline_used))}")
        )
    if offline:
        out.append(Check(area, INFO, f"offline, no host access: {_names(sorted(offline))}"))
    unconnected = [
        v.get("name")
        for v in volumes
        if v.get("online") and v.get("access_control_records") and v.get("num_connections") == 0
    ]
    if unconnected:
        out.append(
            Check(
                area,
                WARNING,
                f"no host connected to {_names(sorted(unconnected))}: host off, or its paths "
                "are down",
            )
        )
    online = len(volumes) - len(offline_used) - len(offline)
    out.append(Check(area, OK, f"{_plural(online, 'volume')} online"))
    return out


async def nimble_network(ctx: NimbleContext) -> list[Check]:
    """Data ports of both controllers: the standby controller takes the data IPs over when
    the active one restarts, so its ports must be up too."""
    area = "Network"
    out: list[Check] = []
    subnets = [
        s
        for s in await ctx.optional("subnets")
        if s.get("allow_iscsi") or "data" in (s.get("type") or "")
    ]
    if subnets:
        up: dict[str, list[str]] = defaultdict(list)
        down: list[str] = []
        sides: set[str] = set()
        for n in await ctx.optional("network_interfaces"):
            ips = [e.get("ip") if isinstance(e, dict) else e for e in n.get("ip_list") or ()]
            if not any(
                in_subnet(ip, s.get("network"), s.get("netmask")) for ip in ips for s in subnets
            ):
                continue
            who = _ctrl(n)
            sides.add(who)
            if (n.get("link_status") or "up") == "up":
                up[who].append(n.get("name") or "?")
            else:
                down.append(f"{who} {n.get('name')}")
        if down:
            out.append(
                Check(
                    area,
                    ERROR,
                    f"data port(s) down: {_names(down)}; the hosts lose those paths when the "
                    "controller takes over",
                )
            )
        for who in sorted(sides - set(up)):
            out.append(Check(area, ERROR, f"{who}: no data port up"))
        if up and not down:
            out.append(
                Check(
                    area,
                    OK,
                    "iSCSI data ports up: "
                    + "; ".join(f"{who} {', '.join(sorted(p))}" for who, p in sorted(up.items())),
                )
            )
    fc = await ctx.optional("fibre_channel_interfaces")
    if fc:
        online: dict[str, int] = defaultdict(int)
        offline = []
        for p in fc:
            link = (p.get("link_info") or {}).get("link_status")
            if p.get("online") and link in (None, "up"):
                online[_ctrl(p)] += 1
            else:
                offline.append(f"{_ctrl(p)} {p.get('name')}")
                online.setdefault(_ctrl(p), 0)
        for who, count in sorted(online.items()):
            if not count:
                out.append(Check(area, ERROR, f"{who}: no FC port online"))
        if offline:
            out.append(
                Check(area, WARNING, f"FC port(s) offline: {_names(offline)}; fewer host paths")
            )
        elif online:
            out.append(
                Check(
                    area,
                    OK,
                    "FC ports online: "
                    + "; ".join(f"{who} ×{n}" for who, n in sorted(online.items())),
                )
            )
    return out


async def nimble_san_paths(ctx: NimbleContext) -> list[Check]:
    """Every FC initiator of a group with volumes logged in through both controllers (the
    standby controller's ports carry the standby paths, ALUA)."""
    area = "SAN paths"
    groups = await ctx.mapped_groups()
    if not groups:
        return [Check(area, INFO, "no volume has host access")]
    out: list[Check] = []
    fc_groups = [g for g in groups if g.get("fc_initiators")]
    if fc_groups:
        port_ctrl = await ctx.fc_ports()
        controllers = sorted(set(port_ctrl.values()))
        try:
            sessions = await ctx.list("fibre_channel_sessions")
        except StorageError:
            sessions = None
        if sessions is None:
            out.append(
                Check(area, INFO, "the FC sessions could not be read (role or NimbleOS version)")
            )
        else:
            logins: dict[str, set[str]] = defaultdict(set)
            for s in sessions:
                initiator = norm_wwn((s.get("initiator_info") or {}).get("wwpn"))
                target = norm_wwn((s.get("target_info") or {}).get("wwpn"))
                if initiator and target in port_ctrl:
                    logins[initiator].add(port_ctrl[target])
            good = []
            for g in fc_groups:
                for i in g.get("fc_initiators") or []:
                    wwpn = norm_wwn(i.get("wwpn"))
                    label = f"{i.get('wwpn')} ({g.get('name')})"
                    seen = logins.get(wwpn or "", set())
                    if not seen:
                        out.append(
                            Check(
                                area,
                                WARNING,
                                f"{label}: not logged in; host off, or its paths are down: "
                                "check it before the update",
                            )
                        )
                    elif missing := [c for c in controllers if c not in seen]:
                        out.append(
                            Check(
                                area,
                                ERROR,
                                f"{label}: logged in only through {', '.join(sorted(seen))}, "
                                f"not through {', '.join(missing)}: the host loses its "
                                "volumes when the controllers fail over",
                            )
                        )
                    else:
                        good.append(label)
            if good:
                out.append(
                    Check(
                        area,
                        OK,
                        f"{_plural(len(good), 'FC initiator')} logged in through both "
                        f"controllers: {_names(good)}",
                    )
                )
    if any(g.get("iscsi_initiators") for g in groups):
        out.append(
            Check(
                area,
                INFO,
                "iSCSI hosts connect to the group's discovery address; the data IPs move to "
                "the standby controller during the update",
            )
        )
    out.append(Check(area, INFO, HPE_MPIO))
    return out


async def nimble_fabrics(ctx: NimbleContext) -> list[Check]:
    if ctx.fabrics is None:
        return []
    ports: dict[str, list[str]] = defaultdict(list)
    for wwpn, who in (await ctx.fc_ports()).items():
        ports[who].append(wwpn)
    hosts = {
        g.get("name") or "?": [
            w for i in g.get("fc_initiators") or [] if (w := norm_wwn(i.get("wwpn")))
        ]
        for g in await ctx.mapped_groups()
        if g.get("fc_initiators")
    }
    return _fabric_checks("SAN fabrics", ctx.fabrics, dict(ports), hosts)


async def nimble_alarms(ctx: NimbleContext) -> list[Check]:
    area = "Alarms"
    alarms = [a for a in await ctx.list("alarms") if a.get("status") in (None, "open")]
    out = []
    for severity, status in (("critical", ERROR), ("warning", WARNING)):
        found = [a for a in alarms if (a.get("severity") or "").lower() == severity]
        if found:
            texts = [
                f"{a.get('object_name') or a.get('array') or '?'}: "
                f"{a.get('activity') or a.get('type')}"
                for a in found
            ]
            out.append(
                Check(area, status, f"{len(found)} open {severity} alarm(s): {_names(texts)}")
            )
    if not out:
        out.append(Check(area, OK, "no open critical or warning alarm"))
    return out


NIMBLE_CHECKS: tuple[Checker, ...] = (
    nimble_group,
    nimble_controllers,
    nimble_pools,
    nimble_volumes,
    nimble_network,
    nimble_san_paths,
    nimble_fabrics,
    nimble_alarms,
)
NIMBLE_AREAS = {
    nimble_group: "Group",
    nimble_controllers: "Controllers",
    nimble_pools: "Pools",
    nimble_volumes: "Volumes",
    nimble_network: "Network",
    nimble_san_paths: "SAN paths",
    nimble_fabrics: "SAN fabrics",
    nimble_alarms: "Alarms",
}
NIMBLE_ESSENTIAL = (nimble_group, nimble_controllers, nimble_network, nimble_san_paths)


async def nimble_readiness(
    driver: NimbleDriver, fabrics: dict[str, set[str]] | None = None
) -> Report:
    return await _run(NimbleContext(driver, fabrics), NIMBLE_CHECKS, NIMBLE_AREAS, NIMBLE_ESSENTIAL)


# --- WSAPI ---------------------------------------------------------------------------------


class WsapiContext:
    def __init__(self, driver: WsapiDriver, fabrics: dict[str, set[str]] | None = None):
        self.driver = driver
        self.fabrics = fabrics
        self._cache: dict[str, Any] = {}

    async def get(self, path: str) -> Any:
        if path not in self._cache:
            self._cache[path] = await self.driver.request("GET", path)
        return self._cache[path]

    async def members(self, path: str) -> list[dict]:
        return (await self.get(path)).get("members") or []

    async def host_ports(self) -> list[dict]:
        """The configured host-facing target ports (FC with a WWN, iSCSI with an address)."""
        out = []
        for p in await self.members("/api/v1/ports"):
            if p.get("mode") not in (None, PORT_TARGET) or p.get("type") not in (None, *HOST_PORT):
                continue
            if p.get("protocol") in (FC, FCOE) and p.get("portWWN"):
                out.append(p)
            elif p.get("protocol") == ISCSI and p.get("IPAddr") not in (None, "", "0.0.0.0"):
                out.append(p)
        return out

    async def exported_hosts(self) -> list[dict]:
        names = sorted(
            {v.get("hostname") for v in await self.members("/api/v1/vluns") if v.get("hostname")}
        )
        hosts = {h.get("name"): h for h in await self.members("/api/v1/hosts")}
        return [hosts.get(n) or {"name": n} for n in names]


def _pair(node: int) -> int:
    """Nodes work in pairs (0-1, 2-3...): a node's ports fail over to its partner's."""
    return node ^ 1


async def wsapi_system(ctx: WsapiContext) -> list[Check]:
    area = "System"
    system = await ctx.get("/api/v1/system")
    nodes = sorted(system.get("clusterNodes") or range(system.get("totalNodes") or 0))
    online = set(system.get("onlineNodes") or nodes)
    out = [Check(area, INFO, WSAPI_UPDATE)]
    missing = [str(n) for n in nodes if n not in online]
    if missing:
        out.append(
            Check(
                area,
                ERROR,
                f"node(s) {', '.join(missing)} not online; the update restarts the nodes one "
                "at a time and needs every node up",
            )
        )
    else:
        out.append(
            Check(
                area,
                OK,
                f"{system.get('name')}: OS {system.get('systemVersion')}, "
                f"{_plural(len(nodes), 'node')} online",
            )
        )
    return out


async def wsapi_ports(ctx: WsapiContext) -> list[Check]:
    """Host ports ready, and their partner port (same slot:port on the other node of the
    pair) ready to take the address over (persistent ports) while a node restarts."""
    area = "Host ports"
    ports = await ctx.host_ports()
    if not ports:
        return [Check(area, INFO, "no host port configured")]
    by_pos = {
        (pos.get("node"), pos.get("slot"), pos.get("cardPort"), p.get("protocol")): p
        for p in ports
        if (pos := p.get("portPos"))
    }
    down, lonely, good = [], [], []
    for (node, slot, card, protocol), p in sorted(by_pos.items(), key=lambda kv: str(kv[0])):
        where = nsp(p.get("portPos"))
        if p.get("linkState") != PORT_READY:
            down.append(where)
            continue
        partner = by_pos.get((_pair(node), slot, card, protocol)) if isinstance(node, int) else None
        if partner is None or partner.get("linkState") != PORT_READY:
            lonely.append(
                f"{where} (partner {_pair(node) if isinstance(node, int) else '?'}:{slot}:{card})"
            )
        else:
            good.append(where)
    out = []
    if down:
        out.append(
            Check(
                area,
                ERROR,
                f"host port(s) not ready: {_names(down)}; the hosts zoned to them lose paths",
            )
        )
    if lonely:
        out.append(
            Check(
                area,
                ERROR,
                f"no ready partner port for {_names(lonely)}: persistent ports cannot keep "
                "the hosts' paths while that node restarts",
            )
        )
    if good and not down and not lonely:
        out.append(
            Check(area, OK, f"{_plural(len(good), 'host port')} ready, each with its partner")
        )
    return out


async def wsapi_cpgs(ctx: WsapiContext) -> list[Check]:
    area = "CPGs"
    out = []
    for c in await ctx.members("/api/v1/cpgs"):
        state = CPG_STATE.get(c.get("state"), "unknown")
        if state == "failed":
            out.append(Check(area, ERROR, f"{c.get('name')} is failed"))
        elif state != "online":
            out.append(Check(area, WARNING, f"{c.get('name')} is {state}"))
    return out


async def wsapi_volumes(ctx: WsapiContext) -> list[Check]:
    area = "Volumes"
    volumes = [v for v in await ctx.members("/api/v1/volumes") if not system_volume(v)]
    failed = [v.get("name") for v in volumes if VOLUME_STATE.get(v.get("state")) == "failed"]
    other = [
        f"{v.get('name')} ({VOLUME_STATE.get(v.get('state'), 'unknown')})"
        for v in volumes
        if VOLUME_STATE.get(v.get("state")) not in ("online", "failed")
    ]
    out = []
    if failed:
        out.append(Check(area, ERROR, f"failed: {_names(sorted(failed))}"))
    if other:
        out.append(Check(area, WARNING, f"not normal: {_names(sorted(other))}"))
    out.append(
        Check(area, OK, f"{_plural(len(volumes) - len(failed) - len(other), 'volume')} normal")
    )
    return out


async def wsapi_paths(ctx: WsapiContext) -> list[Check]:
    """Every host with exported volumes logged in through both nodes of a pair."""
    area = "SAN paths"
    hosts = await ctx.exported_hosts()
    if not hosts:
        return [Check(area, INFO, "no volume is exported")]
    out: list[Check] = []
    good = []
    for h in hosts:
        paths = [*(h.get("FCPaths") or []), *(h.get("iSCSIPaths") or [])]
        nodes = sorted({p["portPos"].get("node") for p in paths if p.get("portPos")}, key=str)
        name = h.get("name") or "?"
        if not paths:
            out.append(Check(area, WARNING, f"{name}: no initiator defined on the host"))
        elif not nodes:
            out.append(
                Check(
                    area,
                    WARNING,
                    f"{name}: no initiator logged in; host off, or its paths are down: check it "
                    "before the update",
                )
            )
        elif len(nodes) == 1:
            out.append(
                Check(
                    area,
                    WARNING,
                    f"{name}: logged in only through node {nodes[0]}; while it restarts the "
                    "host depends on persistent ports (NPIV on the fabric, or the iSCSI "
                    "address moving to the partner)",
                )
            )
        else:
            good.append(f"{name} (nodes {', '.join(map(str, nodes))})")
    if good:
        out.append(
            Check(
                area,
                OK,
                f"{_plural(len(good), 'host')} logged in through two nodes: {_names(good)}",
            )
        )
    out.append(Check(area, INFO, HPE_MPIO))
    return out


async def wsapi_fabrics(ctx: WsapiContext) -> list[Check]:
    if ctx.fabrics is None:
        return []
    ports: dict[str, list[str]] = defaultdict(list)
    for p in await ctx.host_ports():
        wwpn = norm_wwn(p.get("portWWN"))
        if wwpn:
            ports[f"node {(p.get('portPos') or {}).get('node', '?')}"].append(wwpn)
    hosts = {}
    for h in await ctx.exported_hosts():
        wwpns = [w for p in h.get("FCPaths") or [] if (w := norm_wwn(p.get("wwn")))]
        if wwpns:
            hosts[h.get("name") or "?"] = wwpns
    return _fabric_checks("SAN fabrics", ctx.fabrics, dict(ports), hosts)


WSAPI_CHECKS: tuple[Checker, ...] = (
    wsapi_system,
    wsapi_ports,
    wsapi_cpgs,
    wsapi_volumes,
    wsapi_paths,
    wsapi_fabrics,
)
WSAPI_AREAS = {
    wsapi_system: "System",
    wsapi_ports: "Host ports",
    wsapi_cpgs: "CPGs",
    wsapi_volumes: "Volumes",
    wsapi_paths: "SAN paths",
    wsapi_fabrics: "SAN fabrics",
}
WSAPI_ESSENTIAL = (wsapi_system, wsapi_ports, wsapi_paths)


async def wsapi_readiness(
    driver: WsapiDriver, fabrics: dict[str, set[str]] | None = None
) -> Report:
    return await _run(WsapiContext(driver, fabrics), WSAPI_CHECKS, WSAPI_AREAS, WSAPI_ESSENTIAL)


# --- any array -----------------------------------------------------------------------------


async def array_readiness(driver: Any, fabrics: dict[str, set[str]] | None = None) -> Report:
    """The readiness checks of the array's platform."""
    if isinstance(driver, NimbleDriver):
        return await nimble_readiness(driver, fabrics)
    if isinstance(driver, WsapiDriver):
        return await wsapi_readiness(driver, fabrics)
    from app.storage.readiness import check_readiness

    return await check_readiness(driver, fabrics)


# --- command line --------------------------------------------------------------------------


async def _main(args: argparse.Namespace, password: str) -> int:
    kind = NimbleDriver if args.kind == "nimble" else WsapiDriver
    port = args.port or (5392 if args.kind == "nimble" else 443)
    driver = kind(args.host, port, args.user, password, not args.insecure, 60)
    async with driver:
        try:
            report = await array_readiness(driver)
        except StorageError as exc:
            print(f"{args.host}: {exc}", file=sys.stderr)
            return 2
    print(f"HPE update readiness of {args.host}\n")
    print(report.text(), end="")
    print(f"\n{'READY' if report.ready else 'NOT READY'}: {report.summary()}")
    return 0 if report.ready else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only checks of an HPE array before an update."
    )
    parser.add_argument("kind", choices=("nimble", "wsapi"), help="NimbleOS REST or WSAPI")
    parser.add_argument("host", help="array management address")
    parser.add_argument("--port", type=int, default=0, help="default 5392 (nimble), 443 (wsapi)")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--insecure", action="store_true", help="do not verify the TLS certificate")
    args = parser.parse_args(argv)
    password = os.environ.get("HPE_PASSWORD") or getpass.getpass(f"{args.user}@{args.host}: ")
    return asyncio.run(_main(args, password))


if __name__ == "__main__":
    sys.exit(main())
