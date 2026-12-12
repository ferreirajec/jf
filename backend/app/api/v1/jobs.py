from collections import Counter
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession, require_roles
from app.jobs import service
from app.jobs.service import JobError, UpgradeRequest
from app.models import Device, FirmwareImage, Job, JobEvent, JobStatus, JobTarget, Role, User
from app.models.job import ACTIVE_JOB_STATUSES
from app.schemas.job import (
    DeviceJobOut,
    ImageCreate,
    ImageDeviceOut,
    ImageOut,
    ImageUpdate,
    JobActionIn,
    JobDetail,
    JobEventOut,
    JobOut,
    JobPage,
    JobRejectIn,
    JobSummary,
    JobTargetDetail,
    UpgradeJobCreate,
)

router = APIRouter(tags=["jobs"])

can_manage_images = require_roles(Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER)


def _raise(exc: JobError) -> HTTPException:
    return HTTPException(exc.status_code, exc.message)


# --- firmware images ----------------------------------------------------------------------


async def _image_or_404(db: DbSession, image_id: int) -> FirmwareImage:
    image = await db.get(FirmwareImage, image_id)
    if image is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Image not found")
    return image


@router.get("/firmware/images", response_model=list[ImageOut])
async def list_images(db: DbSession, _: CurrentUser) -> list[FirmwareImage]:
    return list(
        await db.scalars(
            select(FirmwareImage).order_by(
                FirmwareImage.vendor, FirmwareImage.platform, FirmwareImage.version.desc()
            )
        )
    )


@router.post(
    "/firmware/images",
    response_model=ImageOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[can_manage_images],
)
async def create_image(db: DbSession, body: ImageCreate) -> FirmwareImage:
    image = FirmwareImage(**body.model_dump())
    db.add(image)
    await db.commit()
    await db.refresh(image)
    return image


@router.patch(
    "/firmware/images/{image_id}", response_model=ImageOut, dependencies=[can_manage_images]
)
async def update_image(db: DbSession, image_id: int, body: ImageUpdate) -> FirmwareImage:
    image = await _image_or_404(db, image_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is None and key in ("vendor", "platform", "version", "filename"):
            raise HTTPException(422, f"{key} is required")
        setattr(image, key, value)
    await db.commit()
    await db.refresh(image)
    return image


@router.delete(
    "/firmware/images/{image_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[can_manage_images],
)
async def delete_image(db: DbSession, image_id: int) -> Response:
    image = await _image_or_404(db, image_id)
    active = await db.scalar(
        select(Job.id).where(Job.image_id == image_id, Job.status.in_(ACTIVE_JOB_STATUSES)).limit(1)
    )
    if active:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Image in use by active job {active}")
    await db.delete(image)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/firmware/images/{image_id}/devices", response_model=list[ImageDeviceOut])
async def image_devices(db: DbSession, _: CurrentUser, image_id: int) -> list[ImageDeviceOut]:
    """Devices of the image's vendor, with whether the image can be installed on each."""
    image = await _image_or_404(db, image_id)
    devices = list(
        await db.scalars(
            select(Device)
            .where(func.lower(Device.vendor) == image.vendor.lower())
            .order_by(Device.hostname)
        )
    )
    busy = await service.busy_devices(db, [d.id for d in devices])
    rows = []
    for device in devices:
        reason = service.ineligible_reason(device, image)
        rows.append(
            ImageDeviceOut(
                device_id=device.id,
                hostname=device.hostname,
                vendor=device.vendor,
                model=device.model,
                site=device.site,
                firmware_version=device.firmware_version,
                ssh_platform=service.device_platform(device, image.platform),
                eligible=reason is None and device.id not in busy,
                reason=reason
                or (f"in active job {busy[device.id]}" if device.id in busy else None),
                up_to_date=(device.firmware_version or "").casefold() == image.version.casefold(),
                busy_job_id=busy.get(device.id),
            )
        )
    return rows


# --- jobs ---------------------------------------------------------------------------------


async def _usernames(db: DbSession, ids: set[int | None]) -> dict[int, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = await db.execute(select(User.id, User.username).where(User.id.in_(wanted)))
    return {user_id: name for user_id, name in rows.all()}


def _actions(job: Job, user: User) -> list[str]:
    actions = []
    approver = service.can_approve(user)
    if job.status == JobStatus.PENDING_APPROVAL and approver:
        if job.created_by_id != user.id or service.get_settings().job_allow_self_approval:
            actions.append("approve")
        actions.append("reject")
    if job.status in ACTIVE_JOB_STATUSES and (approver or job.created_by_id == user.id):
        if not (job.status == JobStatus.RUNNING and job.cancel_requested):
            actions.append("cancel")
    return actions


async def _job_outs(db: DbSession, jobs: list[Job], user: User) -> list[JobOut]:
    ids = [j.id for j in jobs]
    counts: dict[int, Counter] = {i: Counter() for i in ids}
    if ids:
        rows = await db.execute(
            select(JobTarget.job_id, JobTarget.status, func.count())
            .where(JobTarget.job_id.in_(ids))
            .group_by(JobTarget.job_id, JobTarget.status)
        )
        for job_id, target_status, n in rows.all():
            counts[job_id][target_status] = n
    names = await _usernames(db, {j.created_by_id for j in jobs} | {j.approved_by_id for j in jobs})
    return [
        JobOut(
            id=j.id,
            kind=j.kind,
            name=j.name,
            status=j.status,
            dry_run=j.dry_run,
            params=j.params,
            image_id=j.image_id,
            concurrency=j.concurrency,
            max_failures=j.max_failures,
            scheduled_at=j.scheduled_at,
            window_end=j.window_end,
            comment=j.comment,
            created_by=names.get(j.created_by_id) if j.created_by_id else None,
            approved_by=names.get(j.approved_by_id) if j.approved_by_id else None,
            approved_at=j.approved_at,
            cancel_requested=j.cancel_requested,
            started_at=j.started_at,
            finished_at=j.finished_at,
            created_at=j.created_at,
            target_count=sum(counts[j.id].values()),
            target_status=dict(counts[j.id]),
            actions=_actions(j, user),
        )
        for j in jobs
    ]


async def _detail(db: DbSession, job: Job, user: User) -> JobDetail:
    await db.refresh(job)
    (summary,) = await _job_outs(db, [job], user)
    targets = await db.scalars(
        select(JobTarget).where(JobTarget.job_id == job.id).order_by(JobTarget.position)
    )
    events = list(
        await db.scalars(select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.id))
    )
    names = await _usernames(db, {e.user_id for e in events})
    return JobDetail(
        **summary.model_dump(),
        targets=[JobTargetDetail.model_validate(t) for t in targets],
        events=[
            JobEventOut(
                id=e.id,
                action=e.action,
                detail=e.detail,
                username=names.get(e.user_id) if e.user_id else None,
                created_at=e.created_at,
            )
            for e in events
        ],
    )


async def _job_or_404(db: DbSession, job_id: int) -> Job:
    job = await db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return job


@router.get("/jobs", response_model=JobPage)
async def list_jobs(
    db: DbSession,
    user: CurrentUser,
    job_status: Annotated[str | None, Query(alias="status")] = None,
    active: bool | None = None,
    device_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobPage:
    query = select(Job)
    if job_status:
        query = query.where(Job.status == job_status)
    if active is not None:
        condition = Job.status.in_(ACTIVE_JOB_STATUSES)
        query = query.where(condition if active else ~condition)
    if device_id is not None:
        query = query.where(
            Job.id.in_(select(JobTarget.job_id).where(JobTarget.device_id == device_id))
        )
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    jobs = list(await db.scalars(query.order_by(Job.id.desc()).limit(limit).offset(offset)))
    return JobPage(items=await _job_outs(db, jobs, user), total=total or 0)


@router.get("/jobs/summary", response_model=JobSummary)
async def jobs_summary(db: DbSession, user: CurrentUser) -> JobSummary:
    rows = await db.execute(select(Job.status, func.count()).group_by(Job.status))
    by_status = {job_status: n for job_status, n in rows.all()}
    mine = 0
    if service.can_approve(user):
        query = select(func.count()).where(Job.status == JobStatus.PENDING_APPROVAL)
        if not service.get_settings().job_allow_self_approval:
            query = query.where((Job.created_by_id != user.id) | Job.created_by_id.is_(None))
        mine = await db.scalar(query) or 0
    return JobSummary(
        by_status=by_status,
        active=sum(by_status.get(s, 0) for s in ACTIVE_JOB_STATUSES),
        awaiting_my_approval=mine,
    )


@router.post("/jobs/firmware-upgrade", response_model=JobDetail, status_code=201)
async def create_upgrade_job(db: DbSession, user: CurrentUser, body: UpgradeJobCreate) -> JobDetail:
    image = await _image_or_404(db, body.image_id)
    devices = {
        d.id: d for d in await db.scalars(select(Device).where(Device.id.in_(body.device_ids)))
    }
    missing = [i for i in body.device_ids if i not in devices]
    if missing:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Devices not found: {missing}")
    try:
        job = await service.create_upgrade(
            db,
            user,
            UpgradeRequest(
                image=image,
                devices=[devices[i] for i in body.device_ids],
                **body.model_dump(exclude={"image_id", "device_ids"}),
            ),
        )
    except JobError as exc:
        raise _raise(exc) from None
    return await _detail(db, job, user)


@router.get("/jobs/{job_id}", response_model=JobDetail)
async def get_job(db: DbSession, user: CurrentUser, job_id: int) -> JobDetail:
    return await _detail(db, await _job_or_404(db, job_id), user)


@router.post("/jobs/{job_id}/approve", response_model=JobDetail)
async def approve_job(
    db: DbSession, user: CurrentUser, job_id: int, body: JobActionIn | None = None
) -> JobDetail:
    job = await _job_or_404(db, job_id)
    try:
        await service.approve(db, job, user, body.comment if body else None)
    except JobError as exc:
        raise _raise(exc) from None
    return await _detail(db, job, user)


@router.post("/jobs/{job_id}/reject", response_model=JobDetail)
async def reject_job(db: DbSession, user: CurrentUser, job_id: int, body: JobRejectIn) -> JobDetail:
    job = await _job_or_404(db, job_id)
    try:
        await service.reject(db, job, user, body.comment)
    except JobError as exc:
        raise _raise(exc) from None
    return await _detail(db, job, user)


@router.post("/jobs/{job_id}/cancel", response_model=JobDetail)
async def cancel_job(
    db: DbSession, user: CurrentUser, job_id: int, body: JobActionIn | None = None
) -> JobDetail:
    job = await _job_or_404(db, job_id)
    try:
        await service.cancel(db, job, user, body.comment if body else None)
    except JobError as exc:
        raise _raise(exc) from None
    return await _detail(db, job, user)


@router.get("/devices/{device_id}/jobs", response_model=list[DeviceJobOut])
async def device_jobs(db: DbSession, _: CurrentUser, device_id: int) -> list[DeviceJobOut]:
    rows = await db.execute(
        select(JobTarget, Job)
        .join(Job, Job.id == JobTarget.job_id)
        .where(JobTarget.device_id == device_id)
        .order_by(Job.id.desc())
        .limit(50)
    )
    return [
        DeviceJobOut(
            job_id=job.id,
            job_name=job.name,
            job_status=job.status,
            dry_run=job.dry_run,
            status=target.status,
            message=target.message,
            version_before=target.version_before,
            version_after=target.version_after,
            created_at=job.created_at,
            finished_at=target.finished_at,
        )
        for target, job in rows.all()
    ]
