"""Job life cycle: create, approve, reject, cancel, dispatch when due, and run.

    pending-approval --approve--> scheduled --(start time)--> queued --> running
          |                          |                          |          |
        reject                     cancel                     cancel    cancel (stops
          v                          v                          v       before the next
       rejected                  cancelled                  cancelled   device or step)
                                                                           v
                                                     succeeded | failed | cancelled

Dry runs only read from the devices, so they skip the approval.
"""

from __future__ import annotations

import asyncio
import queue
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.discovery.service import run_discovery, ssh_auth
from app.jobs import queue as job_queue
from app.jobs.upgrade import (
    API_UPGRADE_PLATFORMS,
    Cancelled,
    ImageSpec,
    Options,
    Progress,
    UpgradeError,
    compatible,
)
from app.jobs.upgrade import upgrade as run_upgrade
from app.models import (
    Credential,
    Device,
    DeviceStatus,
    DiscoveryRun,
    FirmwareImage,
    Job,
    JobEvent,
    JobKind,
    JobStatus,
    JobTarget,
    Role,
    RunStatus,
    TargetStatus,
    User,
)
from app.models.job import ACTIVE_JOB_STATUSES
from app.vault.credentials import unusable

logger = structlog.get_logger("dcm.jobs")

REQUESTER_ROLES = {
    Role.ADMIN,
    Role.OPERATOR,
    Role.NETWORK_ENGINEER,
    Role.STORAGE_ENGINEER,
    Role.AUTOMATION,
}
APPROVER_ROLES = {Role.ADMIN, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER}
LOG_LIMIT = 200_000  # characters of transcript kept per device
STALE_HEARTBEAT = timedelta(minutes=10)
REQUEUE_AFTER = timedelta(minutes=10)


class JobError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def event(
    db: AsyncSession, job: Job, action: str, user: User | None = None, detail: str | None = None
) -> None:
    db.add(JobEvent(job_id=job.id, user_id=user.id if user else None, action=action, detail=detail))


# --- images and devices ------------------------------------------------------------------


def image_params(image: FirmwareImage) -> dict:
    return {
        "vendor": image.vendor,
        "platform": image.platform,
        "version": image.version,
        "filename": image.filename,
        "source_url": image.source_url,
        "size_bytes": image.size_bytes,
        "md5": image.md5,
    }


def device_platform(device: Device, image_platform: str) -> str | None:
    """The platform an image is matched against: the API platform for arrays updated
    through their API (ONTAP), the SSH platform otherwise."""
    if image_platform in API_UPGRADE_PLATFORMS:
        return device.api_platform or (image_platform if device.api_credential_id else None)
    return device.ssh_platform


def ineligible_reason(device: Device, image: FirmwareImage) -> str | None:
    """Why the image cannot be installed on the device, or None."""
    api = image.platform in API_UPGRADE_PLATFORMS
    if api and device.api_credential_id is None:
        return "no API credential"
    if not api and device.ssh_credential_id is None:
        return "no SSH credential"
    if (device.vendor or "").casefold() != image.vendor.casefold():
        return f"vendor is {device.vendor}, the image is for {image.vendor}"
    platform = device_platform(device, image.platform)
    if api and platform != image.platform:
        return f"API platform is {platform}, the image is for {image.platform}"
    if not compatible(platform, image.platform):
        return f"platform is {platform}, the image is for {image.platform}"
    if (
        image.model_pattern
        and device.model
        and not fnmatchcase(device.model.casefold(), image.model_pattern.casefold())
    ):
        return f"model {device.model} does not match {image.model_pattern}"
    return None


async def busy_devices(
    db: AsyncSession, device_ids: list[int], kind: str | None = None
) -> dict[int, int]:
    """Devices already in an active job (of this kind, or of any): {device_id: job_id}."""
    query = (
        select(JobTarget.device_id, JobTarget.job_id)
        .join(Job, Job.id == JobTarget.job_id)
        .where(JobTarget.device_id.in_(device_ids), Job.status.in_(ACTIVE_JOB_STATUSES))
    )
    if kind is not None:
        query = query.where(Job.kind == kind)
    rows = await db.execute(query)
    return {device_id: job_id for device_id, job_id in rows.all()}


# --- transitions --------------------------------------------------------------------------


@dataclass
class UpgradeRequest:
    image: FirmwareImage
    devices: list[Device]
    name: str | None = None
    reload: bool = True
    dry_run: bool = False
    copy_vrf: str | None = None
    concurrency: int = 1
    max_failures: int = 1
    scheduled_at: datetime | None = None
    window_end: datetime | None = None
    comment: str | None = None


def _queue(job: Job, now: datetime) -> None:
    job.status = JobStatus.QUEUED
    job.queued_at = now


def _start_status(job: Job, now: datetime) -> None:
    """Approved (or needing no approval): wait for the start time or go now."""
    scheduled = _aware(job.scheduled_at)
    if scheduled and scheduled > now:
        job.status = JobStatus.SCHEDULED
    else:
        _queue(job, now)


async def create_upgrade(db: AsyncSession, user: User, req: UpgradeRequest) -> Job:
    if user.role not in REQUESTER_ROLES:
        raise JobError(403, "Insufficient permissions")
    if not req.devices:
        raise JobError(422, "Choose at least one device")
    problems = [
        f"{d.hostname}: {reason}"
        for d in req.devices
        if (reason := ineligible_reason(d, req.image))
    ]
    if problems:
        raise JobError(422, "Not eligible for this image: " + "; ".join(problems))
    busy = await busy_devices(db, [d.id for d in req.devices])
    if busy:
        names = ", ".join(f"{d.hostname} (job {busy[d.id]})" for d in req.devices if d.id in busy)
        raise JobError(409, f"Already in an active job: {names}")
    now = utcnow()
    window_end = _aware(req.window_end)
    scheduled = _aware(req.scheduled_at)
    if window_end and window_end <= (scheduled or now):
        raise JobError(422, "The window must end after the start time")

    action = "Pre-check" if req.dry_run else "Upgrade"
    job = Job(
        kind=JobKind.FIRMWARE_UPGRADE,
        name=req.name or f"{action} to {req.image.vendor} {req.image.version}",
        status=JobStatus.PENDING_APPROVAL,
        params={**image_params(req.image), "reload": req.reload, "copy_vrf": req.copy_vrf},
        image_id=req.image.id,
        dry_run=req.dry_run,
        concurrency=req.concurrency,
        max_failures=req.max_failures,
        scheduled_at=scheduled,
        window_end=window_end,
        comment=req.comment,
        created_by_id=user.id,
        cancel_requested=False,
    )
    return await submit(db, user, job, req.devices)


async def submit(db: AsyncSession, user: User, job: Job, devices: list[Device]) -> Job:
    """Save a new job with one target per device, then approve it automatically when no
    approval is needed (dry runs, or approvals turned off)."""
    db.add(job)
    await db.flush()
    for position, device in enumerate(devices):
        db.add(
            JobTarget(
                job_id=job.id,
                device_id=device.id,
                hostname=device.hostname,
                position=position,
                status=TargetStatus.PENDING,
                log="",
            )
        )
    event(db, job, "created", user, job.comment)
    if job.dry_run or not get_settings().job_require_approval:
        _start_status(job, utcnow())
        event(
            db,
            job,
            "auto-approved",
            None,
            "dry runs do not change anything" if job.dry_run else "approval is not required",
        )
    await db.commit()
    if job.status == JobStatus.QUEUED:
        job_queue.enqueue_job(job.id)
    return job


def can_approve(user: User) -> bool:
    return user.role in APPROVER_ROLES


async def approve(db: AsyncSession, job: Job, user: User, comment: str | None) -> Job:
    if not can_approve(user):
        raise JobError(403, "Only admins and engineers can approve jobs")
    if job.status != JobStatus.PENDING_APPROVAL:
        raise JobError(409, f"The job is {job.status}, not waiting for approval")
    if job.created_by_id == user.id and not get_settings().job_allow_self_approval:
        raise JobError(403, "A job must be approved by someone other than its requester")
    now = utcnow()
    window_end = _aware(job.window_end)
    if window_end and window_end <= now:
        raise JobError(409, "The maintenance window is already over")
    job.approved_by_id = user.id
    job.approved_at = now
    _start_status(job, now)
    event(db, job, "approved", user, comment)
    await db.commit()
    if job.status == JobStatus.QUEUED:
        job_queue.enqueue_job(job.id)
    return job


async def _close_targets(db: AsyncSession, job: Job, status: str, message: str) -> None:
    await db.execute(
        update(JobTarget)
        .where(JobTarget.job_id == job.id, JobTarget.status == TargetStatus.PENDING)
        .values(status=status, message=message)
    )


async def reject(db: AsyncSession, job: Job, user: User, comment: str) -> Job:
    if not can_approve(user):
        raise JobError(403, "Only admins and engineers can reject jobs")
    if job.status != JobStatus.PENDING_APPROVAL:
        raise JobError(409, f"The job is {job.status}, not waiting for approval")
    job.status = JobStatus.REJECTED
    job.finished_at = utcnow()
    await _close_targets(db, job, TargetStatus.CANCELLED, "job rejected")
    event(db, job, "rejected", user, comment)
    await db.commit()
    return job


async def cancel(db: AsyncSession, job: Job, user: User, comment: str | None) -> Job:
    if not (can_approve(user) or job.created_by_id == user.id):
        raise JobError(403, "Only the requester, admins and engineers can cancel a job")
    if job.status == JobStatus.RUNNING:
        if job.cancel_requested:
            raise JobError(409, "Cancellation already requested")
        job.cancel_requested = True
        event(db, job, "cancel-requested", user, comment)
    elif job.status in ACTIVE_JOB_STATUSES:
        job.status = JobStatus.CANCELLED
        job.cancel_requested = True
        job.finished_at = utcnow()
        await _close_targets(db, job, TargetStatus.CANCELLED, "job cancelled")
        event(db, job, "cancelled", user, comment)
    else:
        raise JobError(409, f"The job is already {job.status}")
    await db.commit()
    return job


async def dispatch_due(db: AsyncSession, now: datetime | None = None) -> list[int]:
    """Called every minute: start scheduled jobs whose time has come, expire those whose
    window passed, re-send jobs the worker never picked up, and fail jobs whose worker
    died. Returns the ids handed to the worker."""
    now = now or utcnow()
    queued: list[int] = []
    due = await db.scalars(
        select(Job).where(Job.status == JobStatus.SCHEDULED, Job.scheduled_at <= now)
    )
    for job in due.all():
        window_end = _aware(job.window_end)
        if window_end and window_end <= now:
            job.status = JobStatus.FAILED
            job.finished_at = now
            await _close_targets(db, job, TargetStatus.SKIPPED, "maintenance window missed")
            event(db, job, "expired", None, "the maintenance window ended before the job started")
            continue
        _queue(job, now)
        event(db, job, "queued", None, "start time reached")
        queued.append(job.id)

    lost = await db.scalars(
        select(Job).where(Job.status == JobStatus.QUEUED, Job.queued_at < now - REQUEUE_AFTER)
    )
    for job in lost.all():
        job.queued_at = now
        queued.append(job.id)

    dead = await db.scalars(
        select(Job).where(Job.status == JobStatus.RUNNING, Job.heartbeat_at < now - STALE_HEARTBEAT)
    )
    for job in dead.all():
        await db.execute(
            update(JobTarget)
            .where(JobTarget.job_id == job.id, JobTarget.status == TargetStatus.RUNNING)
            .values(
                status=TargetStatus.FAILED,
                finished_at=now,
                message="interrupted: the worker stopped while this device was in progress",
            )
        )
        await _close_targets(db, job, TargetStatus.SKIPPED, "not started: the worker stopped")
        job.status = JobStatus.FAILED
        job.finished_at = now
        event(db, job, "interrupted", None, "the worker stopped while the job was running")
    await db.commit()
    for job_id in queued:
        job_queue.enqueue_job(job_id)
    return queued


# --- running -------------------------------------------------------------------------------


def _options(job: Job) -> Options:
    s = get_settings()
    return Options(
        reload=bool(job.params.get("reload", True)),
        dry_run=job.dry_run,
        copy_vrf=job.params.get("copy_vrf") or None,
        ssh_timeout=s.ssh_timeout_seconds,
        copy_timeout=s.upgrade_copy_timeout_seconds,
        reload_wait=s.upgrade_reload_wait_seconds,
        poll_interval=s.upgrade_poll_interval_seconds,
        reload_timeout=s.upgrade_reload_timeout_seconds,
    )


def _image(job: Job) -> ImageSpec:
    p = job.params
    return ImageSpec(
        version=p["version"],
        filename=p["filename"],
        source_url=p.get("source_url"),
        size_bytes=p.get("size_bytes"),
        md5=p.get("md5"),
        platform=p.get("platform"),
    )


SessionFactory = Callable[[], AsyncSession] | async_sessionmaker[AsyncSession]


class _Stop:
    reason: str | None = None
    status: str = TargetStatus.SKIPPED


async def run_job(factory: SessionFactory, job_id: int) -> str | None:
    """Run a queued job. Returns its final status, or None when it was not queued (already
    taken by another worker, or cancelled meanwhile)."""
    async with factory() as db:
        now = utcnow()
        result = await db.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.QUEUED)
            .values(status=JobStatus.RUNNING, started_at=now, heartbeat_at=now)
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            await db.rollback()
            return None
        job = await db.get(Job, job_id)
        assert job is not None
        event(db, job, "started")
        await db.commit()
        target_ids = list(
            await db.scalars(
                select(JobTarget.id)
                .where(JobTarget.job_id == job_id, JobTarget.status == TargetStatus.PENDING)
                .order_by(JobTarget.position)
            )
        )
        concurrency, max_failures = max(job.concurrency, 1), job.max_failures
        window_end = _aware(job.window_end)
    structlog.contextvars.bind_contextvars(job_id=job_id)
    logger.info("job started", devices=len(target_ids))

    semaphore = asyncio.Semaphore(concurrency)
    stop = _Stop()
    failures = 0

    async def one(target_id: int) -> None:
        nonlocal failures
        async with semaphore:
            if stop.reason is None:
                async with factory() as db:
                    if await db.scalar(select(Job.cancel_requested).where(Job.id == job_id)):
                        stop.reason, stop.status = "job cancelled", TargetStatus.CANCELLED
                if window_end and utcnow() >= window_end:
                    stop.reason = "not started: the maintenance window ended"
            if stop.reason is not None:
                return
            status = await _run_target(factory, job_id, target_id)
            if status == TargetStatus.FAILED:
                failures += 1
                if max_failures and failures >= max_failures and stop.reason is None:
                    stop.reason = f"not started: the job stopped after {failures} failure(s)"
            elif status == TargetStatus.CANCELLED:
                stop.reason, stop.status = "job cancelled", TargetStatus.CANCELLED

    await asyncio.gather(*(one(t) for t in target_ids))

    async with factory() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        if stop.reason:
            await _close_targets(db, job, stop.status, stop.reason)
        statuses = list(
            await db.scalars(select(JobTarget.status).where(JobTarget.job_id == job_id))
        )
        counts = {s: statuses.count(s) for s in set(statuses)}
        if counts.get(TargetStatus.FAILED):
            job.status = JobStatus.FAILED
        elif job.cancel_requested or counts.get(TargetStatus.CANCELLED):
            job.status = JobStatus.CANCELLED
        else:
            job.status = JobStatus.SUCCEEDED
        job.finished_at = utcnow()
        summary = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
        event(db, job, "finished", None, summary)
        await db.commit()
        final = job.status
    logger.info("job finished", status=final, targets=summary)
    structlog.contextvars.unbind_contextvars("job_id")
    return final


async def _run_target(factory: SessionFactory, job_id: int, target_id: int) -> str:
    async with factory() as db:
        kind = await db.scalar(select(Job.kind).where(Job.id == job_id))
        platform = (await db.scalar(select(Job.params).where(Job.id == job_id)) or {}).get(
            "platform"
        )
    if kind == JobKind.STORAGE:
        from app.storage.jobs import run_storage_target

        return await run_storage_target(factory, job_id, target_id)
    if platform in API_UPGRADE_PLATFORMS:
        from app.storage.upgrade import run_ontap_upgrade_target

        return await run_ontap_upgrade_target(factory, job_id, target_id)
    return await _run_upgrade_target(factory, job_id, target_id)


async def _run_upgrade_target(factory: SessionFactory, job_id: int, target_id: int) -> str:
    async with factory() as db:
        job = await db.get(Job, job_id)
        target = await db.get(JobTarget, target_id)
        assert job is not None and target is not None
        device = await db.get(Device, target.device_id) if target.device_id else None
        credential = (
            await db.get(Credential, device.ssh_credential_id)
            if device and device.ssh_credential_id
            else None
        )
        target.status = TargetStatus.RUNNING
        target.started_at = utcnow()
        problem = await unusable(device, credential, "SSH")
        if problem:
            target.status = TargetStatus.FAILED
            target.finished_at = utcnow()
            target.message = problem
            await db.commit()
            return target.status
        previous_status = device.status
        if not job.dry_run:
            device.status = DeviceStatus.MAINTENANCE
        await db.commit()

        events: queue.SimpleQueue[tuple[str, object]] = queue.SimpleQueue()
        progress = Progress(
            on_step=lambda step: events.put(("step", step)),
            on_log=lambda text: events.put(("log", text)),
            on_version_before=lambda v: events.put(("version_before", v)),
        )

        async def flush() -> None:
            while not events.empty():
                kind, value = events.get()
                if kind == "step":
                    target.step = str(value)
                elif kind == "log":
                    target.log = (target.log + str(value))[-LOG_LIMIT:]
                elif kind == "version_before":
                    target.version_before = value  # type: ignore[assignment]
            job.heartbeat_at = utcnow()
            if await db.scalar(select(Job.cancel_requested).where(Job.id == job_id)):
                progress.cancel.set()
            await db.commit()

        logger.info("device upgrade started", device=target.hostname, dry_run=job.dry_run)
        task = asyncio.ensure_future(
            asyncio.to_thread(
                run_upgrade,
                device.management_ip,
                device.ssh_port,
                ssh_auth(credential),
                device.ssh_platform,
                _image(job),
                _options(job),
                progress,
                host_key=device.ssh_host_key,
                legacy_algorithms=device.ssh_legacy_algorithms,
            )
        )
        while not task.done():
            await asyncio.wait([task], timeout=1)
            await flush()
        await flush()

        reloaded = False
        try:
            outcome = task.result()
        except UpgradeError as exc:
            target.status = TargetStatus.FAILED
            target.message = str(exc)
            # A device that did not come back is down; otherwise nothing changed for it.
            device.status = (
                DeviceStatus.UNREACHABLE if target.step == "waiting" else previous_status
            )
        except Cancelled:
            target.status = TargetStatus.CANCELLED
            target.message = f"cancelled before the {target.step} step"
            device.status = previous_status
        except Exception as exc:  # noqa: BLE001 - recorded on the target
            logger.exception("device upgrade crashed", device=target.hostname)
            target.status = TargetStatus.FAILED
            target.message = f"internal error: {type(exc).__name__}: {exc}"
            device.status = previous_status
        else:
            target.status = outcome.status
            target.message = outcome.message
            target.version_before = outcome.version_before
            target.version_after = outcome.version_after
            device.status = previous_status
            reloaded = outcome.reloaded
            if not device.ssh_platform:
                device.ssh_platform = outcome.platform
        target.finished_at = utcnow()
        await db.commit()
        logger.info(
            "device upgrade finished",
            device=target.hostname,
            status=target.status,
            message=target.message,
        )

        if reloaded:
            # Refresh firmware, inventory and health; also records the firmware change.
            run = DiscoveryRun(device_id=device.id, trigger="job", status=RunStatus.PENDING)
            db.add(run)
            await db.commit()
            run = await run_discovery(db, run.id)
            target.log = (
                target.log
                + f"Discovery after the upgrade: {run.status}"
                + (f" ({run.error})" if run.error else "")
                + "\n"
            )[-LOG_LIMIT:]
            await db.commit()
        return target.status
