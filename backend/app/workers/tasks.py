import asyncio
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401
from app.core.config import get_settings
from app.discovery.service import run_discovery
from app.models import Device, DiscoveryRun, RunStatus
from app.workers.celery_app import celery_app

logger = structlog.get_logger("dcm.worker")


def _run(coro_factory):
    """Run async code from a Celery task with an engine bound to this event loop."""

    async def runner():
        engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                return await coro_factory(db)
        finally:
            await engine.dispose()

    return asyncio.run(runner())


@celery_app.task(name="dcm.discover_device")
def discover_device(run_id: int) -> str:
    structlog.contextvars.bind_contextvars(run_id=run_id)
    try:
        run = _run(lambda db: run_discovery(db, run_id))
        return run.status
    finally:
        structlog.contextvars.clear_contextvars()


async def _queue_stale(db) -> int:
    settings = get_settings()
    cutoff = datetime.now(UTC) - timedelta(minutes=settings.discovery_interval_minutes)
    active = select(DiscoveryRun.device_id).where(
        DiscoveryRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING])
    )
    devices = await db.scalars(
        select(Device).where(
            or_(Device.credential_id.is_not(None), Device.ssh_credential_id.is_not(None)),
            or_(Device.last_discovered_at.is_(None), Device.last_discovered_at < cutoff),
            Device.id.not_in(active),
        )
    )
    run_ids = []
    for device in devices.all():
        # Failed devices are also retried, at most once per interval.
        last_run = await db.scalar(
            select(DiscoveryRun.created_at)
            .where(DiscoveryRun.device_id == device.id)
            .order_by(DiscoveryRun.id.desc())
            .limit(1)
        )
        if last_run and last_run.replace(tzinfo=last_run.tzinfo or UTC) > cutoff:
            continue
        run = DiscoveryRun(device_id=device.id, trigger="scheduled", status=RunStatus.PENDING)
        db.add(run)
        await db.flush()
        run_ids.append(run.id)
    await db.commit()
    for run_id in run_ids:
        discover_device.delay(run_id)
    return len(run_ids)


@celery_app.task(name="dcm.discover_stale_devices")
def discover_stale_devices() -> int:
    queued = _run(_queue_stale)
    if queued:
        logger.info("scheduled discovery queued", devices=queued)
    return queued
