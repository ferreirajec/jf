"""The update-readiness checks of the arrays, run on request or on a schedule, and kept.

The latest result of each array is shown on the Storage page and raises a ``readiness``
alert while it has errors; older results (STORAGE_READINESS_KEEP per array) show how it
changed. A scheduled run skips the arrays in maintenance (an update is under way) and those
a running job is working on. One run at a time per array, on request or scheduled: a lock row
(``storage_readiness_locks``) is taken for the run, and one older than LOCK_STALE is taken over.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import (
    Credential,
    Device,
    DeviceStatus,
    JobTarget,
    StorageReadiness,
    StorageReadinessLock,
    TargetStatus,
)
from app.san.service import fabrics_of_wwpns
from app.storage.base import StorageError
from app.storage.drivers import DRIVERS
from app.storage.hpe_readiness import array_readiness
from app.storage.readiness import ERROR, WARNING
from app.storage.service import driver_for_device
from app.vault.client import VaultError
from app.vault.credentials import resolve

logger = structlog.get_logger("dcm.storage")

# A run reads a handful of endpoints with a 60 s timeout each: a lock this old is left by a
# run that died (worker killed, API restarted) and is taken over.
LOCK_STALE = timedelta(minutes=15)


class ReadinessBusy(StorageError):
    """The checks of the array are already running."""


def utcnow() -> datetime:
    return datetime.now(UTC)


def is_array(device: Device) -> bool:
    """An array the checks apply to: a storage platform and an API credential."""
    return (device.api_platform or "") in DRIVERS and device.api_credential_id is not None


async def run_readiness(db: AsyncSession, device: Device, trigger: str) -> StorageReadiness:
    """Runs the checks of one array and keeps the result, also when the array could not be
    read (``failure``). Raises VaultError when the credential cannot be read from Vault, and
    ReadinessBusy when the checks of the array are already running."""
    device_id, hostname = device.id, device.hostname
    if not await _claim(db, device_id):
        raise ReadinessBusy(f"{hostname}: the checks are already running")
    try:
        return await _run(db, device, trigger)
    except BaseException:
        await db.rollback()
        raise
    finally:
        await _release(db, device_id)


async def _claim(db: AsyncSession, device_id: int) -> bool:
    """Takes the array's lock, in its own commit so that every other session sees it."""
    now = utcnow()
    await db.execute(
        delete(StorageReadinessLock).where(
            StorageReadinessLock.device_id == device_id,
            StorageReadinessLock.started_at < now - LOCK_STALE,
        )
    )
    db.add(StorageReadinessLock(device_id=device_id, started_at=now))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return False
    return True


async def _release(db: AsyncSession, device_id: int) -> None:
    await db.execute(
        delete(StorageReadinessLock).where(StorageReadinessLock.device_id == device_id)
    )
    await db.commit()


async def _run(db: AsyncSession, device: Device, trigger: str) -> StorageReadiness:
    credential = await db.get(Credential, device.api_credential_id)
    if credential is None:
        raise StorageError("the device has no API credential")
    await resolve(credential)
    row = StorageReadiness(device_id=device.id, trigger=trigger, checked_at=utcnow())
    try:
        async with driver_for_device(device, credential, timeout=60) as driver:
            report = await array_readiness(driver, await fabrics_of_wwpns(db))
    except StorageError as exc:
        row.ready, row.errors, row.warnings = False, 0, 0
        row.summary = "could not be checked"
        row.checks = []
        row.failure = str(exc)
    else:
        row.ready = report.ready
        row.errors = sum(c.status == ERROR for c in report.checks)
        row.warnings = sum(c.status == WARNING for c in report.checks)
        row.summary = report.summary()
        row.checks = [
            {"area": c.area, "status": c.status, "detail": c.detail} for c in report.checks
        ]
    db.add(row)
    await db.flush()
    await _prune(db, device.id)
    await db.commit()
    logger.info(
        "readiness checked",
        device=device.hostname,
        trigger=trigger,
        ready=row.ready,
        summary=row.summary,
    )
    return row


async def _prune(db: AsyncSession, device_id: int) -> None:
    keep = max(get_settings().storage_readiness_keep, 1)
    old = (
        await db.scalars(
            select(StorageReadiness.id)
            .where(StorageReadiness.device_id == device_id)
            .order_by(StorageReadiness.checked_at.desc(), StorageReadiness.id.desc())
            .offset(keep)
        )
    ).all()
    if old:
        await db.execute(delete(StorageReadiness).where(StorageReadiness.id.in_(old)))


async def latest(
    db: AsyncSession, device_ids: list[int] | None = None
) -> dict[int, StorageReadiness]:
    """The latest result of each array (of ``device_ids``, or of every array)."""
    newest = select(StorageReadiness.device_id, func.max(StorageReadiness.id).label("id")).group_by(
        StorageReadiness.device_id
    )
    if device_ids is not None:
        newest = newest.where(StorageReadiness.device_id.in_(device_ids))
    ids = [row.id for row in (await db.execute(newest)).all()]
    if not ids:
        return {}
    rows = await db.scalars(select(StorageReadiness).where(StorageReadiness.id.in_(ids)))
    return {r.device_id: r for r in rows}


async def due_arrays(db: AsyncSession) -> list[int]:
    """Arrays whose latest scheduled-or-manual check is older than the interval."""
    hours = get_settings().storage_readiness_interval_hours
    if hours <= 0:
        return []
    busy = select(JobTarget.device_id).where(
        JobTarget.status == TargetStatus.RUNNING, JobTarget.device_id.is_not(None)
    )
    devices = [
        d
        for d in (
            await db.scalars(
                select(Device)
                .where(
                    Device.api_platform.in_(list(DRIVERS)),
                    Device.api_credential_id.is_not(None),
                    Device.status != DeviceStatus.MAINTENANCE,
                    Device.id.not_in(busy),
                    Device.id.not_in(select(StorageReadinessLock.device_id)),
                )
                .order_by(Device.id)
            )
        ).all()
    ]
    last = await latest(db, [d.id for d in devices])
    cutoff = utcnow() - timedelta(hours=hours)
    return [d.id for d in devices if d.id not in last or _aware(last[d.id].checked_at) < cutoff]


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=UTC)


async def check_due(db: AsyncSession) -> int:
    """Runs the checks of the arrays that are due, one after the other. Returns how many."""
    done = 0
    for device_id in await due_arrays(db):
        device = await db.get(Device, device_id)
        if device is None:
            continue
        hostname = device.hostname  # the rollback below expires the device
        try:
            await run_readiness(db, device, "scheduled")
        except (StorageError, VaultError) as exc:
            await db.rollback()
            logger.warning("readiness not checked", device=hostname, error=str(exc))
            continue
        done += 1
    return done
