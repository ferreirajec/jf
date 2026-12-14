import asyncio
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401
from app.alerts.evaluation import evaluate_alerts
from app.alerts.notify import notify
from app.audit.service import purge
from app.core.config import get_settings
from app.discovery.service import run_discovery
from app.jobs.service import dispatch_due, run_job
from app.models import Device, DiscoveryRun, JobTarget, RunStatus, TargetStatus, has_credentials
from app.storage.readiness_service import ReadinessBusy, due_arrays, run_readiness
from app.workers.celery_app import celery_app

logger = structlog.get_logger("dcm.worker")


def _run(coro_factory, *, factory: bool = False):
    """Run async code from a Celery task with an engine bound to this event loop. The
    coroutine gets a session, or with ``factory=True`` the session maker (a job opens
    one session per device it works on)."""

    async def runner():
        engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        try:
            maker = async_sessionmaker(engine, expire_on_commit=False)
            if factory:
                return await coro_factory(maker)
            async with maker() as db:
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
    # Devices a job is working on (an upgrade may be reloading them).
    in_job = select(JobTarget.device_id).where(
        JobTarget.status == TargetStatus.RUNNING, JobTarget.device_id.is_not(None)
    )
    devices = await db.scalars(
        select(Device).where(
            has_credentials(),
            or_(Device.last_discovered_at.is_(None), Device.last_discovered_at < cutoff),
            Device.id.not_in(active),
            Device.id.not_in(in_job),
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


# Jobs are acknowledged when received: a job is never run twice. If the worker dies
# mid-job, the dispatcher sees the heartbeat stop and marks the job failed.
@celery_app.task(
    name="dcm.run_job",
    acks_late=False,
    time_limit=get_settings().job_time_limit_seconds,
)
def run_job_task(job_id: int) -> str | None:
    return _run(lambda maker: run_job(maker, job_id), factory=True)


@celery_app.task(name="dcm.dispatch_jobs")
def dispatch_jobs() -> int:
    queued = _run(dispatch_due)
    if queued:
        logger.info("jobs queued", jobs=queued)
    return len(queued)


async def _evaluate(db) -> dict:
    changes = await evaluate_alerts(db)
    sent = await notify(db, changes)
    return {
        "opened": len(changes.opened),
        "escalated": len(changes.escalated),
        "resolved": len(changes.resolved),
        "notifications": sent,
    }


@celery_app.task(name="dcm.evaluate_alerts")
def evaluate_alerts_task() -> dict:
    result = _run(_evaluate)
    if any(result.values()):
        logger.info("alerts evaluated", **result)
    return result


@celery_app.task(name="dcm.queue_storage_readiness")
def queue_storage_readiness() -> int:
    """One task per array due for its update-readiness checks."""
    due = _run(due_arrays)
    for device_id in due:
        check_storage_readiness.delay(device_id)
    if due:
        logger.info("readiness checks queued", arrays=len(due))
    return len(due)


async def _check_array(db, device_id: int) -> str:
    device = await db.get(Device, device_id)
    if device is None:
        return "gone"
    try:
        row = await run_readiness(db, device, "scheduled")
    except ReadinessBusy:
        # A manual check, or the previous scheduled one, is still running: that one counts.
        return "already running"
    return row.summary


@celery_app.task(name="dcm.check_storage_readiness")
def check_storage_readiness(device_id: int) -> str:
    return _run(lambda db: _check_array(db, device_id))


@celery_app.task(name="dcm.purge_audit")
def purge_audit_task() -> int:
    """Delete audit events older than AUDIT_RETENTION_DAYS."""
    deleted = _run(purge)
    if deleted:
        logger.info("audit events purged", deleted=deleted)
    return deleted
