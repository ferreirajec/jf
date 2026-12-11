from typing import Annotated

import structlog
from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, DbSession, require_roles
from app.discovery import queue
from app.models import Credential, Device, DeviceNeighbor, DeviceStatus, DeviceType, DiscoveryRun
from app.models.discovery import RunStatus
from app.models.user import Role, User
from app.schemas.device import DeviceCreate, DeviceOut, DevicePage, DeviceUpdate
from app.schemas.discovery import DiscoverAllOut, DiscoveryRunOut, NeighborOut

router = APIRouter(prefix="/devices", tags=["devices"])
logger = structlog.get_logger("dcm.api")

can_write = require_roles(Role.OPERATOR, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER)
can_discover = require_roles(
    Role.OPERATOR, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER, Role.AUTOMATION
)


async def _get_or_404(db: DbSession, device_id: int) -> Device:
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    return device


async def _check_credential(db: DbSession, credential_id: int | None) -> None:
    if credential_id is not None and await db.get(Credential, credential_id) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Credential does not exist")


async def _commit(db: DbSession) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Hostname already exists") from None


async def queue_discovery(
    db: DbSession, device: Device, trigger: str, user: User | None
) -> DiscoveryRun:
    """Create a run and hand it to the worker; reuse one that is still pending or running."""
    active = await db.scalar(
        select(DiscoveryRun).where(
            DiscoveryRun.device_id == device.id,
            DiscoveryRun.status.in_([RunStatus.PENDING, RunStatus.RUNNING]),
        )
    )
    if active:
        return active
    run = DiscoveryRun(
        device_id=device.id,
        trigger=trigger,
        requested_by_id=user.id if user else None,
        status=RunStatus.PENDING,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)
    try:
        queue.enqueue_discovery(run.id)
    except Exception as exc:
        logger.error("cannot queue discovery", run_id=run.id, error=str(exc))
        run.status, run.error = RunStatus.FAILED, "task queue unavailable"
        await db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Task queue unavailable") from None
    return run


@router.get("", response_model=DevicePage)
async def list_devices(
    db: DbSession,
    _: CurrentUser,
    search: str | None = None,
    vendor: str | None = None,
    device_type: DeviceType | None = None,
    device_status: Annotated[DeviceStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DevicePage:
    query = select(Device)
    if search:
        pattern = f"%{search}%"
        query = query.where(
            or_(
                Device.hostname.ilike(pattern),
                Device.management_ip.ilike(pattern),
                Device.sys_name.ilike(pattern),
            )
        )
    if vendor:
        query = query.where(Device.vendor.ilike(vendor))
    if device_type:
        query = query.where(Device.device_type == device_type)
    if device_status:
        query = query.where(Device.status == device_status)

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(query.order_by(Device.hostname).limit(limit).offset(offset))
    return DevicePage(items=[DeviceOut.model_validate(d) for d in rows], total=total or 0)


@router.post(
    "", response_model=DeviceOut, status_code=status.HTTP_201_CREATED, dependencies=[can_write]
)
async def create_device(db: DbSession, body: DeviceCreate) -> Device:
    await _check_credential(db, body.credential_id)
    data = body.model_dump()
    data["management_ip"] = str(body.management_ip)
    device = Device(**data)
    db.add(device)
    await _commit(db)
    await db.refresh(device)
    return device


@router.post("/discover-all", response_model=DiscoverAllOut, status_code=status.HTTP_202_ACCEPTED)
async def discover_all(db: DbSession, user: CurrentUser, _=can_discover) -> DiscoverAllOut:
    devices = await db.scalars(select(Device).where(Device.credential_id.is_not(None)))
    queued = 0
    for device in devices.all():
        await queue_discovery(db, device, "manual", user)
        queued += 1
    return DiscoverAllOut(queued=queued)


@router.get("/{device_id}", response_model=DeviceOut)
async def get_device(db: DbSession, _: CurrentUser, device_id: int) -> Device:
    return await _get_or_404(db, device_id)


@router.patch("/{device_id}", response_model=DeviceOut, dependencies=[can_write])
async def update_device(db: DbSession, device_id: int, body: DeviceUpdate) -> Device:
    device = await _get_or_404(db, device_id)
    data = body.model_dump(exclude_unset=True)
    if "credential_id" in data:
        await _check_credential(db, data["credential_id"])
    for field, value in data.items():
        if field == "management_ip" and value is not None:
            value = str(value)
        if field == "snmp_port" and value is None:
            continue
        setattr(device, field, value)
    await _commit(db)
    await db.refresh(device)
    return device


@router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[can_write])
async def delete_device(db: DbSession, device_id: int) -> Response:
    device = await _get_or_404(db, device_id)
    await db.delete(device)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{device_id}/discover",
    response_model=DiscoveryRunOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def discover_device(
    db: DbSession, user: CurrentUser, device_id: int, _=can_discover
) -> DiscoveryRun:
    device = await _get_or_404(db, device_id)
    if device.credential_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Assign an SNMP credential to the device first"
        )
    return await queue_discovery(db, device, "manual", user)


@router.get("/{device_id}/discovery-runs", response_model=list[DiscoveryRunOut])
async def list_discovery_runs(
    db: DbSession,
    _: CurrentUser,
    device_id: int,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[DiscoveryRun]:
    await _get_or_404(db, device_id)
    rows = await db.scalars(
        select(DiscoveryRun)
        .where(DiscoveryRun.device_id == device_id)
        .order_by(DiscoveryRun.id.desc())
        .limit(limit)
    )
    return list(rows)


@router.get("/{device_id}/neighbors", response_model=list[NeighborOut])
async def list_neighbors(db: DbSession, _: CurrentUser, device_id: int) -> list[DeviceNeighbor]:
    await _get_or_404(db, device_id)
    rows = await db.scalars(
        select(DeviceNeighbor)
        .where(DeviceNeighbor.device_id == device_id)
        .order_by(DeviceNeighbor.local_port)
    )
    return list(rows)
