"""Which conditions hold now, and the alerts that follow from them.

Each condition has a key (``health:12``, ``capacity:7:aggr1``...). The evaluation opens an
alert for a new key, updates the active alert of a key still present (and re-opens an
acknowledged one whose severity went up), and resolves the alerts whose key is gone.
A failed job is an event: its alert is raised once and stays until someone resolves it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.firmware import Compliance, evaluate
from app.models import (
    ACTIVE_ALERT_STATUSES,
    Alert,
    AlertCategory,
    AlertSeverity,
    AlertStatus,
    Device,
    DeviceStatus,
    FirmwareBaseline,
    HealthSensor,
    Job,
    JobStatus,
    StoragePool,
    User,
)
from app.san.service import redundancy

EVENT_PREFIXES = ("job-failed:",)  # alerts that do not resolve by themselves
SENSORS_SHOWN = 8


def utcnow() -> datetime:
    return datetime.now(UTC)


def rank(severity: str) -> int:
    return AlertSeverity(severity).rank


def is_event(key: str) -> bool:
    return key.startswith(EVENT_PREFIXES)


def capacity(n: float | None) -> str:
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n:.0f} B"
        n /= 1024
    return f"{n:.1f} PiB"


@dataclass
class Condition:
    key: str
    category: str
    severity: str
    title: str
    detail: str | None = None
    device: Device | None = None
    job_id: int | None = None


@dataclass
class Changes:
    opened: list[Alert] = field(default_factory=list)
    escalated: list[Alert] = field(default_factory=list)
    resolved: list[Alert] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.opened or self.escalated or self.resolved)


async def _device_conditions(db: AsyncSession) -> list[Condition]:
    devices = (await db.scalars(select(Device).order_by(Device.hostname))).all()
    baselines = list((await db.scalars(select(FirmwareBaseline))).all())
    out: list[Condition] = []
    sick = [d.id for d in devices if d.health_status in ("warning", "critical")]
    sensors: dict[int, list[HealthSensor]] = {}
    if sick:
        rows = await db.scalars(
            select(HealthSensor)
            .where(
                HealthSensor.device_id.in_(sick),
                HealthSensor.status.in_(["warning", "critical"]),
            )
            .order_by(HealthSensor.device_id, HealthSensor.status.desc(), HealthSensor.name)
        )
        for s in rows:
            sensors.setdefault(s.device_id, []).append(s)

    for d in devices:
        if d.status == DeviceStatus.UNREACHABLE:
            out.append(
                Condition(
                    f"reachability:{d.id}",
                    AlertCategory.REACHABILITY,
                    AlertSeverity.CRITICAL,
                    f"{d.hostname} is unreachable",
                    d.last_discovery_error or "the last discovery could not reach it",
                    d,
                )
            )
        elif d.health_status in ("warning", "critical"):
            found = sensors.get(d.id, [])
            lines = [
                f"{s.name}: {s.status}"
                + (f" ({s.value:g}{' ' + s.unit if s.unit else ''})" if s.value is not None else "")
                for s in found[:SENSORS_SHOWN]
            ]
            if len(found) > SENSORS_SHOWN:
                lines.append(f"and {len(found) - SENSORS_SHOWN} more")
            out.append(
                Condition(
                    f"health:{d.id}",
                    AlertCategory.HEALTH,
                    AlertSeverity.CRITICAL
                    if d.health_status == "critical"
                    else AlertSeverity.WARNING,
                    f"{d.hostname}: health {d.health_status}",
                    "; ".join(lines) or None,
                    d,
                )
            )
        result = evaluate(d, baselines)
        if result.status == Compliance.NON_COMPLIANT and result.baseline is not None:
            b = result.baseline
            out.append(
                Condition(
                    f"compliance:{d.id}",
                    AlertCategory.COMPLIANCE,
                    AlertSeverity.WARNING,
                    f"{d.hostname}: firmware {d.firmware_version} is not approved",
                    f"Baseline {b.name} approves {', '.join(b.approved_versions)}.",
                    d,
                )
            )

    out.extend(await _capacity_conditions(db, {d.id: d for d in devices}))
    return out


async def _capacity_conditions(db: AsyncSession, by_id: dict[int, Device]) -> list[Condition]:
    """Pools past the provisioning limit, named as the array names them (aggregate, pool,
    CPG). The CPGs of a WSAPI array share the system's free space: one alert for the system."""
    from app.storage.drivers import DRIVERS, SHARED_FREE_SPACE

    settings = get_settings()
    out: list[Condition] = []
    shared: dict[int, list[StoragePool]] = {}
    targets: list[tuple[int, str, str, int, int, int | None]] = []
    for pool in (await db.scalars(select(StoragePool).order_by(StoragePool.name))).all():
        d = by_id.get(pool.device_id)
        platform = (d.api_platform if d else None) or "netapp_ontap"
        if platform in SHARED_FREE_SPACE:
            shared.setdefault(pool.device_id, []).append(pool)
            continue
        if not pool.size_bytes or pool.used_bytes is None:
            continue
        term = DRIVERS[platform].pool_term if platform in DRIVERS else "aggregate"
        targets.append(
            (
                pool.device_id,
                pool.name,
                f"{term} {pool.name}",
                pool.used_bytes,
                pool.size_bytes,
                pool.available_bytes,
            )
        )
    for device_id, pools in shared.items():
        used = sum(p.used_bytes or 0 for p in pools)
        free = max((p.available_bytes or 0 for p in pools), default=0)
        if used + free:
            targets.append((device_id, "system", "system", used, used + free, free))
    for device_id, key, what, used, size, free in targets:
        percent = 100 * used / size
        if percent < settings.storage_max_pool_usage_percent:
            continue
        d = by_id.get(device_id)
        host = d.hostname if d else f"device {device_id}"
        out.append(
            Condition(
                f"capacity:{device_id}:{key}",
                AlertCategory.CAPACITY,
                AlertSeverity.CRITICAL
                if percent >= settings.alert_pool_critical_percent
                else AlertSeverity.WARNING,
                f"{host}: {what} {percent:.0f}% used",
                f"{capacity(free)} free of {capacity(size)}; the limit "
                f"for provisioning is {settings.storage_max_pool_usage_percent:g}%.",
                d,
            )
        )
    return out


async def _readiness_conditions(db: AsyncSession) -> list[Condition]:
    """Arrays whose latest update-readiness checks found errors. An array that could not be
    read raises none here: the discovery's reachability alert covers it."""
    from app.storage.readiness_service import latest

    out: list[Condition] = []
    for device_id, row in sorted((await latest(db)).items()):
        if row.failure or row.errors == 0:
            continue
        d = await db.get(Device, device_id)
        if d is None:
            continue
        errors = [c for c in row.checks or [] if c.get("status") == "error"]
        lines = [f"{c.get('area')}: {c.get('detail')}" for c in errors[:SENSORS_SHOWN]]
        if len(errors) > SENSORS_SHOWN:
            lines.append(f"and {len(errors) - SENSORS_SHOWN} more")
        out.append(
            Condition(
                f"readiness:{device_id}",
                AlertCategory.READINESS,
                AlertSeverity.WARNING,
                f"{d.hostname}: not ready for an update ({row.summary})",
                "; ".join(lines) or None,
                d,
            )
        )
    return out


async def _job_conditions(db: AsyncSession) -> list[Condition]:
    settings = get_settings()
    out: list[Condition] = []
    names = {u.id: u.username for u in (await db.scalars(select(User))).all()}
    waiting = await db.scalars(
        select(Job).where(Job.status == JobStatus.PENDING_APPROVAL).order_by(Job.id)
    )
    for job in waiting.all():
        out.append(
            Condition(
                f"job-approval:{job.id}",
                AlertCategory.JOB,
                AlertSeverity.INFO,
                f"Job {job.id} waits for approval: {job.name}",
                f"Requested by {names.get(job.created_by_id or 0, '?')}"
                + (f": {job.comment}" if job.comment else ""),
                job_id=job.id,
            )
        )
    since = utcnow() - timedelta(hours=settings.alert_failed_job_hours)
    failed = await db.scalars(
        select(Job).where(Job.status == JobStatus.FAILED, Job.finished_at >= since).order_by(Job.id)
    )
    for job in failed.all():
        out.append(
            Condition(
                f"job-failed:{job.id}",
                AlertCategory.JOB,
                AlertSeverity.WARNING,
                f"Job {job.id} failed: {job.name}",
                None,
                job_id=job.id,
            )
        )
    return out


async def _san_conditions(db: AsyncSession) -> list[Condition]:
    """Hosts and arrays that reach a single fabric, once at least two are known."""
    groups, _ = await redundancy(db)
    if len({name for g in groups for name in g.fabrics}) < 2:
        return []
    return [
        Condition(
            f"san-fabric:{g.kind}:{g.name}",
            AlertCategory.SAN,
            AlertSeverity.WARNING,
            f"{'Storage' if g.kind == 'storage' else 'Host'} {g.name} reaches only fabric "
            f"{g.fabrics[0]}",
            f"logged in with {', '.join(g.wwpns)}; with a single fabric, a switch failure or a "
            "switch update cuts its SAN paths",
        )
        for g in groups
        if g.status == "single-fabric"
    ]


async def _hci_conditions(db: AsyncSession) -> list[Condition]:
    """The SimpliVity checks in error or warning, one alert per check and target."""
    from app.compute import hci
    from app.compute.drivers import HCI_PLATFORMS
    from app.models import HciCluster, HciDatastore, HciHost

    settings = get_settings()
    out: list[Condition] = []
    devices = (await db.scalars(select(Device).where(Device.api_platform.in_(HCI_PLATFORMS)))).all()
    for d in devices:

        async def rows(model, device=d):
            return list(await db.scalars(select(model).where(model.device_id == device.id)))

        findings = hci.checks(
            await rows(HciCluster),
            await rows(HciHost),
            await rows(HciDatastore),
            settings.storage_max_pool_usage_percent,
            settings.alert_pool_critical_percent,
        )
        for f in findings:
            if f.severity == "ok":
                continue
            out.append(
                Condition(
                    f"hci:{d.id}:{f.check}",
                    AlertCategory.HCI,
                    AlertSeverity.CRITICAL if f.severity == "error" else AlertSeverity.WARNING,
                    f"SimpliVity {f.target}: {f.message}",
                    f"{f.area} check on federation {d.hostname}",
                    device=d,
                )
            )
    return out


async def _vlan_conditions(db: AsyncSession) -> list[Condition]:
    """Host NICs whose VLANs the switch port does not carry (access port, trunk without the
    VLAN, the VLAN as native), one alert per switch port."""
    from app.compute import connections

    out: dict[str, Condition] = {}
    for c in await connections.build(db, kind="network"):
        if not c.issues or c.target_device_id is None:
            continue
        port = (c.switch_port or {}).get("name") or c.target_port
        key = f"vlan:{c.target_device_id}:{port}"
        out.setdefault(
            key,
            Condition(
                key,
                AlertCategory.VLAN,
                AlertSeverity.WARNING,
                f"VLAN mismatch: {c.source} {c.source_port} on {c.target_name} {port}",
                "; ".join(c.issues),
                device=await db.get(Device, c.target_device_id),
            ),
        )
    return list(out.values())


async def current_conditions(db: AsyncSession) -> list[Condition]:
    return [
        *(await _device_conditions(db)),
        *(await _job_conditions(db)),
        *(await _san_conditions(db)),
        *(await _hci_conditions(db)),
        *(await _vlan_conditions(db)),
        *(await _readiness_conditions(db)),
    ]


async def evaluate_alerts(db: AsyncSession) -> Changes:
    now = utcnow()
    conditions = {c.key: c for c in await current_conditions(db)}
    active = {
        a.key: a
        for a in (
            await db.scalars(select(Alert).where(Alert.status.in_(ACTIVE_ALERT_STATUSES)))
        ).all()
    }
    changes = Changes()
    for key, c in conditions.items():
        alert = active.get(key)
        if alert is None:
            if is_event(key) and await db.scalar(select(Alert.id).where(Alert.key == key).limit(1)):
                continue  # already raised (and resolved by someone)
            alert = Alert(
                key=key,
                category=c.category,
                status=AlertStatus.OPEN,
                first_seen_at=now,
                device_id=c.device.id if c.device else None,
                hostname=c.device.hostname if c.device else None,
                job_id=c.job_id,
                severity=c.severity,
                title=c.title,
                detail=c.detail,
                last_seen_at=now,
            )
            db.add(alert)
            changes.opened.append(alert)
            continue
        if rank(c.severity) > rank(alert.severity):
            alert.status = AlertStatus.OPEN  # worse than when it was acknowledged
            alert.acknowledged_at = alert.acknowledged_by = None
            changes.escalated.append(alert)
        alert.severity, alert.title, alert.detail = c.severity, c.title, c.detail
        if c.device:
            alert.hostname = c.device.hostname
        alert.last_seen_at = now
    for key, alert in active.items():
        if key not in conditions and not is_event(key):
            alert.status = AlertStatus.RESOLVED
            alert.resolved_at = now
            changes.resolved.append(alert)
    await db.commit()
    return changes
