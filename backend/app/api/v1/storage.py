"""Storage arrays: capacity, volumes and LUNs from the last discovery, and provisioning
jobs (create, resize, delete a volume)."""

from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, or_, select

from app.api.deps import CurrentUser, DbSession
from app.api.v1.jobs import _detail
from app.core.config import get_settings
from app.jobs.service import REQUESTER_ROLES, JobError
from app.models import (
    Credential,
    Device,
    Job,
    JobKind,
    JobTarget,
    StorageLun,
    StoragePool,
    StorageReadiness,
    StorageSvm,
    StorageVolume,
)
from app.models.job import ACTIVE_JOB_STATUSES
from app.schemas.job import JobDetail
from app.schemas.storage import (
    LunOut,
    PoolOut,
    ReadinessBrief,
    ReadinessCheckOut,
    ReadinessOut,
    StorageJobCreate,
    StorageSummary,
    StorageSystemDetail,
    StorageSystemOut,
    SvmOut,
    VolumeOut,
)
from app.storage.base import GIB
from app.storage.drivers import DRIVERS, SHARED_FREE_SPACE
from app.storage.jobs import StorageRequest, create_storage_job
from app.storage.readiness_service import ReadinessBusy, latest, run_readiness
from app.vault.client import VaultError

router = APIRouter(tags=["storage"])


async def _systems(db: DbSession, device_ids: list[int] | None = None) -> list[Device]:
    query = select(Device).where(
        or_(
            Device.api_credential_id.is_not(None),
            Device.id.in_(select(StoragePool.device_id)),
        )
    )
    if device_ids is not None:
        query = query.where(Device.id.in_(device_ids))
    return list(await db.scalars(query.order_by(Device.hostname)))


async def _system_outs(db: DbSession, devices: list[Device]) -> list[StorageSystemOut]:
    ids = [d.id for d in devices]
    pools: dict[int, list[StoragePool]] = defaultdict(list)
    for pool in await db.scalars(select(StoragePool).where(StoragePool.device_id.in_(ids))):
        pools[pool.device_id].append(pool)

    async def counts(model) -> dict[int, int]:
        rows = await db.execute(
            select(model.device_id, func.count())
            .where(model.device_id.in_(ids))
            .group_by(model.device_id)
        )
        return dict(rows.all())  # type: ignore[arg-type]

    svms, volumes, luns = (
        await counts(StorageSvm),
        await counts(StorageVolume),
        await counts(StorageLun),
    )
    provisioned = dict(
        (
            await db.execute(
                select(
                    StorageVolume.device_id, func.coalesce(func.sum(StorageVolume.size_bytes), 0)
                )
                .where(StorageVolume.device_id.in_(ids), StorageVolume.is_svm_root.is_(False))
                .group_by(StorageVolume.device_id)
            )
        ).all()  # type: ignore[arg-type]
    )
    checked = await latest(db, ids)
    outs = []
    for d in devices:
        mine = pools.get(d.id, [])
        last = checked.get(d.id)
        outs.append(
            StorageSystemOut(
                device_id=d.id,
                hostname=d.hostname,
                management_ip=d.management_ip,
                vendor=d.vendor,
                model=d.model,
                firmware_version=d.firmware_version,
                site=d.site,
                status=d.status,
                api_platform=d.api_platform,
                has_api_credential=d.api_credential_id is not None,
                discovered_at=max((p.discovered_at for p in mine), default=None),
                pool_count=len(mine),
                svm_count=svms.get(d.id, 0),
                volume_count=volumes.get(d.id, 0),
                lun_count=luns.get(d.id, 0),
                **_capacity(d, mine),
                provisioned_bytes=int(provisioned.get(d.id, 0) or 0),
                readiness=ReadinessBrief(
                    checked_at=last.checked_at,
                    trigger=last.trigger,
                    ready=last.ready,
                    errors=last.errors,
                    warnings=last.warnings,
                    summary=last.summary,
                    failure=last.failure,
                )
                if last
                else None,
            )
        )
    return outs


def _capacity(device: Device, pools: list[StoragePool]) -> dict[str, int]:
    used = sum(p.used_bytes or 0 for p in pools)
    if device.api_platform in SHARED_FREE_SPACE:
        # Each pool (CPG) reports the system's free space: count it once.
        free = max((p.available_bytes or 0 for p in pools), default=0)
        return {"size_bytes": used + free, "used_bytes": used, "available_bytes": free}
    return {
        "size_bytes": sum(p.size_bytes or 0 for p in pools),
        "used_bytes": used,
        "available_bytes": sum(p.available_bytes or 0 for p in pools),
    }


async def _busy_volumes(db: DbSession, device_ids: list[int]) -> dict[tuple[int, str, str], int]:
    """Volumes in an active storage job: {(device_id, svm, name): job_id}."""
    rows = await db.execute(
        select(JobTarget.device_id, Job)
        .join(Job, Job.id == JobTarget.job_id)
        .where(
            Job.kind == JobKind.STORAGE,
            Job.status.in_(ACTIVE_JOB_STATUSES),
            JobTarget.device_id.in_(device_ids),
        )
    )
    return {
        (device_id, job.params.get("svm"), job.params.get("name")): job.id
        for device_id, job in rows.all()
    }


async def _volume_outs(
    db: DbSession, volumes: list[StorageVolume], hostnames: dict[int, str]
) -> list[VolumeOut]:
    device_ids = list({v.device_id for v in volumes})
    lun_counts: dict[tuple[int, str | None, str | None], int] = defaultdict(int)
    rows = await db.execute(
        select(StorageLun.device_id, StorageLun.svm, StorageLun.volume, func.count())
        .where(StorageLun.device_id.in_(device_ids))
        .group_by(StorageLun.device_id, StorageLun.svm, StorageLun.volume)
    )
    for device_id, svm, volume, n in rows.all():
        lun_counts[(device_id, svm, volume)] = n
    busy = await _busy_volumes(db, device_ids)
    return [
        VolumeOut.model_validate(v).model_copy(
            update={
                "hostname": hostnames.get(v.device_id),
                "lun_count": lun_counts[(v.device_id, v.svm, v.name)],
                "busy_job_id": busy.get((v.device_id, v.svm or "", v.name)),
            }
        )
        for v in volumes
    ]


@router.get("/storage/summary", response_model=StorageSummary)
async def storage_summary(db: DbSession, _: CurrentUser) -> StorageSummary:
    systems = await _system_outs(db, await _systems(db))
    active = await db.scalar(
        select(func.count()).where(Job.kind == JobKind.STORAGE, Job.status.in_(ACTIVE_JOB_STATUSES))
    )
    return StorageSummary(
        systems=systems,
        size_bytes=sum(s.size_bytes for s in systems),
        used_bytes=sum(s.used_bytes for s in systems),
        available_bytes=sum(s.available_bytes for s in systems),
        provisioned_bytes=sum(s.provisioned_bytes for s in systems),
        volume_count=sum(s.volume_count for s in systems),
        lun_count=sum(s.lun_count for s in systems),
        active_jobs=active or 0,
        max_pool_usage_percent=get_settings().storage_max_pool_usage_percent,
    )


@router.get("/storage/systems/{device_id}", response_model=StorageSystemDetail)
async def storage_system(db: DbSession, _: CurrentUser, device_id: int) -> StorageSystemDetail:
    devices = await _systems(db, [device_id])
    if not devices:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Storage system not found")
    (summary,) = await _system_outs(db, devices)

    async def rows(model, *order):
        return list(
            await db.scalars(select(model).where(model.device_id == device_id).order_by(*order))
        )

    volumes = await rows(StorageVolume, StorageVolume.svm, StorageVolume.name)
    return StorageSystemDetail(
        **summary.model_dump(),
        pools=[PoolOut.model_validate(p) for p in await rows(StoragePool, StoragePool.name)],
        svms=[SvmOut.model_validate(s) for s in await rows(StorageSvm, StorageSvm.name)],
        volumes=await _volume_outs(db, volumes, {device_id: devices[0].hostname}),
        luns=[LunOut.model_validate(x) for x in await rows(StorageLun, StorageLun.name)],
    )


@router.get("/storage/volumes", response_model=list[VolumeOut])
async def storage_volumes(
    db: DbSession,
    _: CurrentUser,
    device_id: int | None = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    include_root: bool = False,
) -> list[VolumeOut]:
    query = select(StorageVolume)
    if device_id is not None:
        query = query.where(StorageVolume.device_id == device_id)
    if not include_root:
        query = query.where(StorageVolume.is_svm_root.is_(False))
    if search:
        escaped = search.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{escaped}%"
        query = query.where(
            or_(
                func.lower(StorageVolume.name).like(like, escape="\\"),
                func.lower(StorageVolume.svm).like(like, escape="\\"),
            )
        )
    volumes = list(
        await db.scalars(
            query.order_by(StorageVolume.device_id, StorageVolume.svm, StorageVolume.name).limit(
                2000
            )
        )
    )
    hostnames = dict(
        (
            await db.execute(
                select(Device.id, Device.hostname).where(
                    Device.id.in_({v.device_id for v in volumes})
                )
            )
        ).all()  # type: ignore[arg-type]
    )
    return await _volume_outs(db, volumes, hostnames)


@router.post("/jobs/storage", response_model=JobDetail, status_code=201)
async def create_storage(db: DbSession, user: CurrentUser, body: StorageJobCreate) -> JobDetail:
    device = await db.get(Device, body.device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")

    def size(value: float | None) -> int | None:
        return int(value * GIB) if value else None

    try:
        job = await create_storage_job(
            db,
            user,
            StorageRequest(
                device=device,
                operation=body.operation,
                svm=body.svm,
                name=body.name,
                pool=body.pool,
                size_bytes=size(body.size_gib),
                protocol=body.protocol,
                nfs_clients=body.nfs_clients,
                initiators=body.initiators,
                os_type=body.os_type,
                lun_size_bytes=size(body.lun_size_gib),
                dry_run=body.dry_run,
                scheduled_at=body.scheduled_at,
                window_end=body.window_end,
                comment=body.comment,
            ),
        )
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    return await _detail(db, job, user)


@router.post("/storage/systems/{device_id}/readiness", response_model=ReadinessOut)
async def storage_readiness(db: DbSession, user: CurrentUser, device_id: int) -> ReadinessOut:
    """Checks, read-only, whether the array is in a state to be updated. ONTAP: HA, takeover
    and giveback, aggregates, LIFs, SAN paths through both nodes, disks, SMB, SnapMirror...
    HPE: controllers / nodes, host ports and paths through both, pools, volumes, alarms."""
    if user.role not in REQUESTER_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot run checks on devices")
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    if (device.api_platform or "netapp_ontap") not in DRIVERS:  # empty: the default, ONTAP
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "The checks are for storage arrays"
        )
    credential = (
        await db.get(Credential, device.api_credential_id) if device.api_credential_id else None
    )
    if credential is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "The device has no API credential"
        )
    try:
        row = await run_readiness(db, device, "manual")
    except ReadinessBusy as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except VaultError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Vault: {exc}") from None
    if row.failure:
        # Kept (the Storage page shows it), and reported as the array's answer.
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"{device.hostname}: {row.failure}")
    return _readiness_out(device, row)


def _readiness_out(device: Device, row: StorageReadiness) -> ReadinessOut:
    return ReadinessOut(
        device_id=device.id,
        hostname=device.hostname,
        checked_at=row.checked_at,
        trigger=row.trigger,
        ready=row.ready,
        errors=row.errors,
        warnings=row.warnings,
        summary=row.summary,
        checks=[ReadinessCheckOut(**c) for c in row.checks or []],
        failure=row.failure,
    )


async def _array(db: DbSession, device_id: int) -> Device:
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    return device


@router.get("/storage/systems/{device_id}/readiness", response_model=ReadinessOut)
async def last_readiness(db: DbSession, user: CurrentUser, device_id: int) -> ReadinessOut:
    """The latest update-readiness checks of the array (on request or scheduled)."""
    device = await _array(db, device_id)
    row = (await latest(db, [device_id])).get(device_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The array has not been checked yet")
    return _readiness_out(device, row)


@router.get("/storage/systems/{device_id}/readiness/history", response_model=list[ReadinessOut])
async def readiness_history(db: DbSession, user: CurrentUser, device_id: int) -> list[ReadinessOut]:
    """The kept results, newest first, without their checks."""
    device = await _array(db, device_id)
    rows = await db.scalars(
        select(StorageReadiness)
        .where(StorageReadiness.device_id == device_id)
        .order_by(StorageReadiness.checked_at.desc(), StorageReadiness.id.desc())
    )
    return [_readiness_out(device, r).model_copy(update={"checks": []}) for r in rows]
