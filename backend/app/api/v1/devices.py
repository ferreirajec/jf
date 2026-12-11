from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, DbSession, require_roles
from app.models.device import Device, DeviceStatus, DeviceType
from app.models.user import Role
from app.schemas.device import DeviceCreate, DeviceOut, DevicePage, DeviceUpdate

router = APIRouter(prefix="/devices", tags=["devices"])

can_write = require_roles(Role.OPERATOR, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER)


async def _get_or_404(db: DbSession, device_id: int) -> Device:
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    return device


async def _commit(db: DbSession) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Hostname already exists") from None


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
            or_(Device.hostname.ilike(pattern), Device.management_ip.ilike(pattern))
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
    data = body.model_dump()
    data["management_ip"] = str(body.management_ip)
    device = Device(**data)
    db.add(device)
    await _commit(db)
    await db.refresh(device)
    return device


@router.get("/{device_id}", response_model=DeviceOut)
async def get_device(db: DbSession, _: CurrentUser, device_id: int) -> Device:
    return await _get_or_404(db, device_id)


@router.patch("/{device_id}", response_model=DeviceOut, dependencies=[can_write])
async def update_device(db: DbSession, device_id: int, body: DeviceUpdate) -> Device:
    device = await _get_or_404(db, device_id)
    for field, value in body.model_dump(exclude_unset=True).items():
        if field == "management_ip" and value is not None:
            value = str(value)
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
