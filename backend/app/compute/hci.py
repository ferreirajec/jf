"""Hyperconverged infrastructure (HPE SimpliVity): what a federation reports and the checks
DataCenter Manager runs on it.

A SimpliVity federation is a set of OmniStack clusters; every node runs an OmniStack
Virtual Controller (OVC, the "SimpliVity Virtual Appliance") that pools the node's disks into
the cluster's storage. Two-node clusters need an Arbiter (a Windows service outside the
cluster) to break ties. The checks look at:

- versions: every host and cluster on the same OmniStack release, no upgrade left failed,
  running or not committed (feature level not raised, rollback still possible);
- the Arbiter: configured where required, and connected;
- the virtual controllers: every OVC alive;
- the federation: single-node clusters, datastores with a single replica;
- storage: the cluster's physical capacity used, and the health of the disks, RAID
  controller and battery of each node.

The checks take any objects with the attributes of the dataclasses below, so they run on
what a discovery returned as well as on the rows stored in the database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Hardware and disk states that are fine; anything else is reported.
GOOD = {"green", "healthy", "ok", "online", "normal", "good", "present", "optimal", "ready"}
BAD = {"red", "failed", "fail", "faulty", "critical", "missing", "offline", "error", "dead"}
LIFE_WARNING = 10  # % of SSD life left


@dataclass
class HciCluster:
    name: str
    ref: str | None = None
    datacenter: str | None = None
    version: str | None = None
    hypervisor_type: str | None = None
    members: list[str] = field(default_factory=list)  # host names
    arbiter_address: str | None = None
    arbiter_configured: bool | None = None
    arbiter_required: bool | None = None
    arbiter_connected: bool | None = None
    upgrade_state: str | None = None
    allocated_bytes: int | None = None  # physical capacity of the cluster
    used_bytes: int | None = None
    free_bytes: int | None = None
    stored_vm_data_bytes: int | None = None
    capacity_savings_bytes: int | None = None
    efficiency_ratio: str | None = None
    deduplication_ratio: str | None = None
    compression_ratio: str | None = None
    time_zone: str | None = None


@dataclass
class HciHost:
    name: str
    ref: str | None = None
    cluster: str | None = None
    model: str | None = None
    version: str | None = None
    state: str | None = None  # of the OVC: ALIVE, FAULTY, SUSPECTED, MANAGED, REMOVED…
    upgrade_state: str | None = None
    can_rollback: bool | None = None
    current_feature_level: int | None = None
    potential_feature_level: int | None = None
    management_ip: str | None = None
    storage_ip: str | None = None
    federation_ip: str | None = None
    virtual_controller_name: str | None = None
    hypervisor_management_system: str | None = None
    hypervisor_management_system_name: str | None = None
    compute_cluster_name: str | None = None
    allocated_bytes: int | None = None
    used_bytes: int | None = None
    free_bytes: int | None = None
    serial_number: str | None = None
    manufacturer: str | None = None
    firmware_revision: str | None = None
    hardware_status: str | None = None
    raid_status: str | None = None
    battery_status: str | None = None
    # [{slot, serial_number, model, firmware, status, health, capacity_bytes,
    #   life_remaining, media_type}]
    disks: list[dict] = field(default_factory=list)
    hardware_error: str | None = None  # the hardware could not be read


@dataclass
class HciDatastore:
    name: str
    ref: str | None = None
    cluster: str | None = None
    size_bytes: int | None = None
    policy: str | None = None
    single_replica: bool | None = None
    mount_directory: str | None = None


@dataclass
class HciInventory:
    rest_api_version: str | None = None
    svtfs_version: str | None = None
    clusters: list[HciCluster] = field(default_factory=list)
    hosts: list[HciHost] = field(default_factory=list)
    datastores: list[HciDatastore] = field(default_factory=list)


@dataclass
class Finding:
    severity: str  # error | warning | ok
    area: str  # version | arbiter | controller | federation | storage | hardware
    target: str  # "cluster SVT-Lisboa", "host svt01", "datastore DS1", "federation"
    message: str
    check: str  # stable id of the check, for alerts


def version_key(version: str | None) -> tuple[int, ...]:
    """'Release 4.1.3.220' -> (4, 1, 3, 220); unknown sorts first."""
    return tuple(int(n) for n in re.findall(r"\d+", version or ""))


def lowest_version(versions) -> str | None:
    known = [v for v in versions if v]
    return min(known, key=version_key) if known else None


def _state(value: Any) -> str:
    return str(value or "").strip().lower()


def _bad(value: Any) -> bool:
    s = _state(value)
    return bool(s) and (s in BAD or any(word in s for word in ("fail", "critical", "fault")))


def _not_good(value: Any) -> bool:
    s = _state(value)
    return bool(s) and s not in GOOD


def _pct(used: int | None, total: int | None) -> float | None:
    if not total or used is None:
        return None
    return 100.0 * used / total


def checks(
    clusters: list,
    hosts: list,
    datastores: list,
    warn_percent: float = 85,
    critical_percent: float = 97,
) -> list[Finding]:
    """Every check, worst first; one "ok" finding per area that has no problem."""
    out: list[Finding] = []

    def add(severity, area, target, message, check):
        out.append(Finding(severity, area, target, message, check))

    # --- versions ------------------------------------------------------------------------
    versions = sorted({c.version for c in clusters if c.version}, key=version_key)
    if len(versions) > 1:
        add(
            "warning",
            "version",
            "federation",
            f"OmniStack versions differ between clusters: {', '.join(versions)}; finish the "
            "upgrade of the federation",
            "version-federation",
        )
    for h in hosts:
        cluster = next((c for c in clusters if c.name == h.cluster), None)
        if cluster and cluster.version and h.version and h.version != cluster.version:
            add(
                "warning",
                "version",
                f"host {h.name}",
                f"OmniStack {h.version} while cluster {cluster.name} runs {cluster.version}",
                f"version-host:{h.name}",
            )
        up = _state(h.upgrade_state)
        if "fail" in up:
            add(
                "error",
                "version",
                f"host {h.name}",
                f"the last OmniStack upgrade failed ({h.upgrade_state})",
                f"upgrade-failed:{h.name}",
            )
        elif up in ("in_progress", "running", "upgrading"):
            add(
                "warning",
                "version",
                f"host {h.name}",
                "an OmniStack upgrade is in progress",
                f"upgrade-running:{h.name}",
            )
        if (
            h.current_feature_level is not None
            and h.potential_feature_level is not None
            and h.current_feature_level < h.potential_feature_level
        ) or h.can_rollback:
            add(
                "warning",
                "version",
                f"host {h.name}",
                "the OmniStack upgrade is not committed (rollback still possible, feature level "
                f"{h.current_feature_level} of {h.potential_feature_level}); commit it once "
                "every node is upgraded",
                f"upgrade-uncommitted:{h.name}",
            )
    for c in clusters:
        if "fail" in _state(c.upgrade_state):
            add(
                "error",
                "version",
                f"cluster {c.name}",
                f"the cluster upgrade failed ({c.upgrade_state})",
                f"upgrade-failed:{c.name}",
            )
    if not any(f.area == "version" for f in out) and (clusters or hosts):
        add(
            "ok",
            "version",
            "federation",
            f"every node runs OmniStack {versions[0] if versions else '?'}",
            "version",
        )

    # --- arbiter -------------------------------------------------------------------------
    for c in clusters:
        nodes = len(c.members or ()) or sum(1 for h in hosts if h.cluster == c.name)
        required = c.arbiter_required if c.arbiter_required is not None else nodes == 2
        configured = (
            c.arbiter_configured if c.arbiter_configured is not None else bool(c.arbiter_address)
        )
        target = f"cluster {c.name}"
        if required and not configured:
            add(
                "error",
                "arbiter",
                target,
                f"{nodes}-node cluster without an Arbiter: a node failure can stop the cluster",
                f"arbiter-missing:{c.name}",
            )
        elif configured and c.arbiter_connected is False:
            add(
                "error",
                "arbiter",
                target,
                f"the Arbiter {c.arbiter_address or ''} is not connected".replace("  ", " "),
                f"arbiter-down:{c.name}",
            )
        elif configured:
            add("ok", "arbiter", target, f"Arbiter {c.arbiter_address} connected", "arbiter")
        else:
            add("ok", "arbiter", target, f"no Arbiter needed ({nodes} nodes)", "arbiter")

    # --- virtual controllers ------------------------------------------------------------
    for h in hosts:
        state = (h.state or "").upper()
        ovc = h.virtual_controller_name or "OVC"
        if state and state != "ALIVE":
            add(
                "warning" if state in ("MANAGED", "REMOVED") else "error",
                "controller",
                f"host {h.name}",
                f"virtual controller {ovc} is {state}",
                f"ovc:{h.name}",
            )
    if hosts and not any(f.area == "controller" for f in out):
        add("ok", "controller", "federation", f"all {len(hosts)} virtual controllers alive", "ovc")

    # --- federation ----------------------------------------------------------------------
    for c in clusters:
        nodes = len(c.members or ()) or sum(1 for h in hosts if h.cluster == c.name)
        if nodes == 1:
            add(
                "warning",
                "federation",
                f"cluster {c.name}",
                "single-node cluster: its data has no second copy inside the cluster "
                "(only backups to other clusters protect it)",
                f"single-node:{c.name}",
            )
    for d in datastores:
        if d.single_replica:
            add(
                "warning",
                "federation",
                f"datastore {d.name}",
                "single-replica datastore: its VMs have no HA copy on a second node",
                f"single-replica:{d.name}",
            )
    if clusters and not any(f.area == "federation" for f in out):
        add(
            "ok",
            "federation",
            "federation",
            f"{len(clusters)} cluster(s), {len(hosts)} node(s), every datastore with HA",
            "federation",
        )

    # --- storage -------------------------------------------------------------------------
    for c in clusters:
        pct = _pct(c.used_bytes, c.allocated_bytes)
        if pct is None:
            continue
        target = f"cluster {c.name}"
        if pct >= critical_percent:
            add(
                "error",
                "storage",
                target,
                f"{pct:.0f}% of the physical capacity used",
                f"cap:{c.name}",
            )
        elif pct >= warn_percent:
            add(
                "warning",
                "storage",
                target,
                f"{pct:.0f}% of the physical capacity used",
                f"cap:{c.name}",
            )
        else:
            ratio = f", efficiency {c.efficiency_ratio}" if c.efficiency_ratio else ""
            add("ok", "storage", target, f"{pct:.0f}% of the physical capacity used{ratio}", "cap")

    # --- hardware ------------------------------------------------------------------------
    for h in hosts:
        target = f"host {h.name}"
        problems = 0
        if h.hardware_error:
            add(
                "warning",
                "hardware",
                target,
                f"hardware not read: {h.hardware_error}",
                f"hw-read:{h.name}",
            )
            continue
        for label, value in (
            ("node", h.hardware_status),
            ("RAID controller", h.raid_status),
            ("RAID battery", h.battery_status),
        ):
            if _not_good(value):
                problems += 1
                add(
                    "error" if _bad(value) else "warning",
                    "hardware",
                    target,
                    f"{label} status {value}",
                    f"hw:{h.name}:{label}",
                )
        for disk in h.disks or ():
            where = f"disk in slot {disk.get('slot')}" + (
                f" ({disk['serial_number']})" if disk.get("serial_number") else ""
            )
            status = disk.get("health") or disk.get("status")
            if _not_good(disk.get("status")) or _not_good(disk.get("health")):
                problems += 1
                bad = _bad(disk.get("status")) or _bad(disk.get("health"))
                add(
                    "error" if bad else "warning",
                    "storage",
                    target,
                    f"{where}: {status}",
                    f"disk:{h.name}:{disk.get('slot')}",
                )
                continue  # a failed disk needs no wear warning on top
            life = disk.get("life_remaining")
            if isinstance(life, int | float) and life <= LIFE_WARNING:
                problems += 1
                add(
                    "warning",
                    "storage",
                    target,
                    f"{where}: {life:.0f}% of its life left; plan the replacement",
                    f"disk-life:{h.name}:{disk.get('slot')}",
                )
        if not problems:
            add(
                "ok",
                "hardware",
                target,
                f"hardware and {len(h.disks or ())} disk(s) healthy",
                "hw",
            )

    order = {"error": 0, "warning": 1, "ok": 2}
    return sorted(out, key=lambda f: order[f.severity])
