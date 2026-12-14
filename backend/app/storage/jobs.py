"""Storage provisioning as jobs: create, resize or delete a volume on an array, with the
same approval workflow as firmware upgrades. One job changes one volume on one array."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.discovery.service import run_discovery
from app.jobs.service import (
    LOG_LIMIT,
    REQUESTER_ROLES,
    JobError,
    SessionFactory,
    _aware,
    submit,
    utcnow,
)
from app.jobs.upgrade import Cancelled
from app.models import (
    Credential,
    Device,
    DiscoveryRun,
    Job,
    JobKind,
    JobTarget,
    RunStatus,
    StoragePool,
    StorageSvm,
    StorageVolume,
    TargetStatus,
    User,
)
from app.models.job import ACTIVE_JOB_STATUSES
from app.storage.base import GIB, Hooks, Operation, StorageError, gib
from app.storage.drivers import DRIVERS, PROVISIONING_PLATFORMS
from app.storage.hpe_common import initiator_list
from app.storage.service import driver_for_device
from app.vault.credentials import unusable

logger = structlog.get_logger("dcm.storage")

OPERATIONS = ("create-volume", "resize-volume", "delete-volume")
PROTOCOLS = ("nfs", "iscsi", "fc", "none")
SVM_PROTOCOL = {"nfs": "nfs", "iscsi": "iscsi", "fc": "fcp"}  # as the inventory names them


@dataclass
class StorageRequest:
    device: Device
    operation: str
    svm: str
    name: str
    pool: str | None = None
    size_bytes: int | None = None
    protocol: str = "none"
    nfs_clients: list[str] = field(default_factory=list)
    initiators: list[str] = field(default_factory=list)
    os_type: str = "linux"
    lun_size_bytes: int | None = None
    dry_run: bool = False
    scheduled_at: datetime | None = None
    window_end: datetime | None = None
    comment: str | None = None


def ineligible_reason(device: Device) -> str | None:
    if device.api_credential_id is None:
        return "no API credential"
    if (device.api_platform or "netapp_ontap") not in DRIVERS:
        return f"no storage driver for {device.api_platform}"
    if (device.api_platform or "netapp_ontap") not in PROVISIONING_PLATFORMS:
        return f"provisioning is not available for {device.api_platform} yet"
    return None


async def _check(db: AsyncSession, req: StorageRequest) -> None:
    """Validate against the inventory stored by the last discovery. The driver checks the
    array again before changing anything, so this only catches mistakes early."""
    device = req.device
    reason = ineligible_reason(device)
    if reason:
        raise JobError(422, f"{device.hostname}: {reason}")
    driver = DRIVERS[device.api_platform or "netapp_ontap"]
    ontap = driver.platform == "netapp_ontap"
    term = driver.pool_term[0].upper() + driver.pool_term[1:]
    if not driver.volume_name.match(req.name):
        raise JobError(422, f"Volume names: {driver.volume_name_hint}")
    svms = {
        s.name: s
        for s in await db.scalars(select(StorageSvm).where(StorageSvm.device_id == device.id))
    }
    if not svms:
        raise JobError(422, f"{device.hostname}: no storage inventory yet; run a discovery first")
    svm = svms.get(req.svm)
    where = "SVM" if ontap else "System"
    if svm is None:
        raise JobError(422, f"{where} {req.svm} not found on {device.hostname}")
    if svm.state not in (None, "running"):
        raise JobError(422, f"{where} {req.svm} is {svm.state}")
    volume = await db.scalar(
        select(StorageVolume).where(
            StorageVolume.device_id == device.id,
            StorageVolume.svm == req.svm,
            StorageVolume.name == req.name,
        )
    )
    if req.operation == "create-volume":
        if volume is not None:
            raise JobError(409, f"Volume {req.name} already exists on {where} {req.svm}")
        if not req.pool or not req.size_bytes:
            raise JobError(422, f"Choose {'an' if ontap else 'a'} {driver.pool_term} and a size")
        pool = await db.scalar(
            select(StoragePool).where(
                StoragePool.device_id == device.id, StoragePool.name == req.pool
            )
        )
        if pool is None:
            raise JobError(422, f"{term} {req.pool} not found on {device.hostname}")
        if pool.available_bytes is not None and req.size_bytes > pool.available_bytes:
            raise JobError(422, f"{term} {req.pool} has {gib(pool.available_bytes)} free")
        if req.protocol not in driver.protocols:
            raise JobError(
                422,
                f"{req.protocol.upper()} volumes cannot be provisioned on {device.hostname} "
                f"(choose {', '.join(driver.protocols)})",
            )
        if req.protocol != "none" and SVM_PROTOCOL[req.protocol] not in (svm.protocols or []):
            raise JobError(422, f"{req.protocol.upper()} is not enabled on {where} {req.svm}")
        if req.protocol == "nfs" and not req.nfs_clients:
            raise JobError(422, "List the NFS clients allowed to mount the volume")
        if req.protocol in ("iscsi", "fc") and not req.initiators:
            kind = "iSCSI initiators (IQN)" if req.protocol == "iscsi" else "FC WWPNs"
            raise JobError(422, f"List the {kind} of the hosts")
        if req.protocol in ("iscsi", "fc") and not ontap:
            try:
                req.initiators = initiator_list(req.protocol, req.initiators)
            except StorageError as exc:
                raise JobError(422, str(exc)) from None
        if req.protocol == "iscsi" and ontap:
            req.lun_size_bytes = req.lun_size_bytes or int(req.size_bytes * 0.9)
            if req.lun_size_bytes > req.size_bytes:
                raise JobError(422, "The LUN cannot be larger than its volume")
    else:
        if volume is None:
            raise JobError(404, f"Volume {req.name} not found on {where} {req.svm}")
        if volume.is_svm_root:
            raise JobError(422, f"Volume {req.name} is the root volume of SVM {req.svm}")
        if req.operation == "resize-volume":
            if not req.size_bytes:
                raise JobError(422, "Give the new size")
            if req.size_bytes == volume.size_bytes:
                raise JobError(422, f"Volume {req.name} is already {gib(req.size_bytes)}")
            if not driver.can_shrink and volume.size_bytes and req.size_bytes < volume.size_bytes:
                raise JobError(
                    422,
                    f"Volume {req.name} is {gib(volume.size_bytes)}: volumes on "
                    f"{device.hostname} can grow but not shrink",
                )
            if volume.used_bytes and req.size_bytes < volume.used_bytes:
                raise JobError(
                    422,
                    f"Volume {req.name} holds {gib(volume.used_bytes)}; "
                    f"it cannot shrink to {gib(req.size_bytes)}",
                )
    upgrade = await db.scalar(
        select(Job.id)
        .join(JobTarget, JobTarget.job_id == Job.id)
        .where(
            Job.kind == JobKind.FIRMWARE_UPGRADE,
            Job.status.in_(ACTIVE_JOB_STATUSES),
            JobTarget.device_id == device.id,
        )
        .limit(1)
    )
    if upgrade:
        raise JobError(409, f"{device.hostname} is in active upgrade job {upgrade}")
    # Two active jobs on the same volume would race each other.
    active = await db.scalars(
        select(Job)
        .join(JobTarget, JobTarget.job_id == Job.id)
        .where(
            Job.kind == JobKind.STORAGE,
            Job.status.in_(ACTIVE_JOB_STATUSES),
            JobTarget.device_id == device.id,
        )
    )
    for job in active.all():
        if job.params.get("svm") == req.svm and job.params.get("name") == req.name:
            raise JobError(409, f"Volume {req.name} is already in active job {job.id}")


def _title(req: StorageRequest) -> str:
    where = f"{req.svm} on {req.device.hostname}"
    if req.operation == "create-volume":
        text = f"Create volume {req.name} ({gib(req.size_bytes)}) in {where}"
    elif req.operation == "resize-volume":
        text = f"Resize volume {req.name} to {gib(req.size_bytes)} in {where}"
    else:
        text = f"Delete volume {req.name} in {where}"
    return ("Pre-check: " + text) if req.dry_run else text


async def create_storage_job(db: AsyncSession, user: User, req: StorageRequest) -> Job:
    if user.role not in REQUESTER_ROLES:
        raise JobError(403, "Insufficient permissions")
    if req.operation not in OPERATIONS:
        raise JobError(422, f"Unknown operation {req.operation}")
    await _check(db, req)
    scheduled, window_end = _aware(req.scheduled_at), _aware(req.window_end)
    if window_end and window_end <= (scheduled or utcnow()):
        raise JobError(422, "The window must end after the start time")
    create = req.operation == "create-volume"
    ontap = (req.device.api_platform or "netapp_ontap") == "netapp_ontap"
    params = {
        "operation": req.operation,
        "platform": req.device.api_platform or "netapp_ontap",
        "svm": req.svm,
        "name": req.name,
        "pool": req.pool if create else None,
        "size_bytes": req.size_bytes if req.operation != "delete-volume" else None,
        "protocol": req.protocol if create else None,
        "nfs_clients": req.nfs_clients if create and req.protocol == "nfs" else [],
        "initiators": req.initiators if create and req.protocol in ("iscsi", "fc") else [],
        "os_type": req.os_type if create and req.protocol == "iscsi" and ontap else None,
        "lun_size_bytes": req.lun_size_bytes if create and req.protocol == "iscsi" else None,
    }
    job = Job(
        kind=JobKind.STORAGE,
        name=_title(req),
        status="pending-approval",
        params=params,
        dry_run=req.dry_run,
        concurrency=1,
        max_failures=1,
        scheduled_at=scheduled,
        window_end=window_end,
        comment=req.comment,
        created_by_id=user.id,
        cancel_requested=False,
    )
    return await submit(db, user, job, [req.device])


# --- running -------------------------------------------------------------------------------


async def run_storage_target(factory: SessionFactory, job_id: int, target_id: int) -> str:
    async with factory() as db:
        job = await db.get(Job, job_id)
        target = await db.get(JobTarget, target_id)
        assert job is not None and target is not None
        device = await db.get(Device, target.device_id) if target.device_id else None
        credential = (
            await db.get(Credential, device.api_credential_id)
            if device and device.api_credential_id
            else None
        )
        target.status = TargetStatus.RUNNING
        target.started_at = utcnow()
        problem = await unusable(device, credential, "API")
        if problem:
            target.status = TargetStatus.FAILED
            target.finished_at = utcnow()
            target.message = problem
            await db.commit()
            return target.status
        await db.commit()

        async def step(name: str) -> None:
            target.step = name
            job.heartbeat_at = utcnow()
            await db.commit()

        async def log(text: str) -> None:
            target.log = (target.log + text)[-LOG_LIMIT:]
            job.heartbeat_at = utcnow()
            await db.commit()

        async def check_cancel() -> None:
            if await db.scalar(select(Job.cancel_requested).where(Job.id == job_id)):
                raise Cancelled()

        operation = Operation.from_params(job.params)
        logger.info(
            "storage operation started",
            device=target.hostname,
            operation=operation.kind,
            volume=operation.name,
            dry_run=job.dry_run,
        )
        changed = False
        try:
            async with driver_for_device(device, credential, timeout=60) as driver:
                message = await driver.run(
                    operation,
                    Hooks(step=step, log=log, check_cancel=check_cancel),
                    job.dry_run,
                    get_settings().storage_max_pool_usage_percent,
                )
        except StorageError as exc:
            target.status = TargetStatus.FAILED
            target.message = str(exc)
            # A failure after the pre-checks may have left part of the change behind.
            changed = target.step not in (None, "pre-checks")
        except Cancelled:
            target.status = TargetStatus.CANCELLED
            target.message = "cancelled before the change"
        except Exception as exc:  # noqa: BLE001 - recorded on the target
            logger.exception("storage operation crashed", device=target.hostname)
            target.status = TargetStatus.FAILED
            target.message = f"internal error: {type(exc).__name__}: {exc}"
            changed = target.step not in (None, "pre-checks")
        else:
            target.status = TargetStatus.SUCCEEDED
            target.message = message
            changed = not job.dry_run
        target.finished_at = utcnow()
        await db.commit()
        logger.info(
            "storage operation finished",
            device=target.hostname,
            status=target.status,
            message=target.message,
        )

        if changed:
            # Refresh the stored inventory so the Storage page shows the change.
            run = DiscoveryRun(device_id=device.id, trigger="job", status=RunStatus.PENDING)
            db.add(run)
            await db.commit()
            run = await run_discovery(db, run.id)
            target.log = (
                target.log
                + f"Discovery after the change: {run.status}"
                + (f" ({run.error})" if run.error else "")
                + "\n"
            )[-LOG_LIMIT:]
            await db.commit()
        return target.status


__all__ = ["GIB", "StorageRequest", "create_storage_job", "ineligible_reason", "run_storage_target"]
