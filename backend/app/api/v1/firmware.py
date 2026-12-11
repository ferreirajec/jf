from collections import Counter
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, DbSession, require_roles
from app.firmware import Compliance, ComplianceResult, evaluate
from app.models import Device, FirmwareBaseline, FirmwareChange, InventoryItem
from app.models.user import Role
from app.schemas.firmware import (
    BaselineCreate,
    BaselineOut,
    BaselineUpdate,
    ComplianceReport,
    DeviceCompliance,
    DeviceFirmware,
    FirmwareChangeOut,
    InventoryItemOut,
)

router = APIRouter(tags=["inventory & firmware"])

can_manage = require_roles(Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER)

CATEGORY_ORDER = ["chassis", "stack", "module", "cpu", "power-supply", "fan", "transceiver"]


def _row(device: Device, result: ComplianceResult) -> DeviceCompliance:
    return DeviceCompliance(
        device_id=device.id,
        hostname=device.hostname,
        vendor=device.vendor,
        model=device.model,
        device_type=device.device_type,
        firmware_version=device.firmware_version,
        status=result.status,
        baseline_id=result.baseline.id if result.baseline else None,
        baseline_name=result.baseline.name if result.baseline else None,
        target_version=result.target_version,
        last_discovered_at=device.last_discovered_at,
    )


async def _baselines(db: DbSession) -> list[FirmwareBaseline]:
    return list(await db.scalars(select(FirmwareBaseline).order_by(FirmwareBaseline.name)))


async def _device_or_404(db: DbSession, device_id: int) -> Device:
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    return device


# --- per device ------------------------------------------------------------------------


@router.get("/devices/{device_id}/inventory", response_model=list[InventoryItemOut])
async def device_inventory(db: DbSession, _: CurrentUser, device_id: int) -> list[InventoryItem]:
    await _device_or_404(db, device_id)
    items = list(
        await db.scalars(select(InventoryItem).where(InventoryItem.device_id == device_id))
    )
    order = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    return sorted(items, key=lambda i: (order.get(i.category, 99), i.ent_index))


@router.get("/devices/{device_id}/firmware", response_model=DeviceFirmware)
async def device_firmware(db: DbSession, _: CurrentUser, device_id: int) -> DeviceFirmware:
    device = await _device_or_404(db, device_id)
    history = await db.scalars(
        select(FirmwareChange)
        .where(FirmwareChange.device_id == device_id)
        .order_by(FirmwareChange.id.desc())
        .limit(50)
    )
    return DeviceFirmware(
        compliance=_row(device, evaluate(device, await _baselines(db))),
        history=[FirmwareChangeOut.model_validate(h) for h in history],
    )


# --- fleet -----------------------------------------------------------------------------


@router.get("/firmware/compliance", response_model=ComplianceReport)
async def compliance_report(
    db: DbSession,
    _: CurrentUser,
    compliance_status: Annotated[Compliance | None, Query(alias="status")] = None,
    baseline_id: int | None = None,
) -> ComplianceReport:
    baselines = await _baselines(db)
    rows = [
        _row(d, evaluate(d, baselines))
        for d in await db.scalars(select(Device).order_by(Device.hostname))
    ]
    summary = Counter(r.status for r in rows)
    if compliance_status:
        rows = [r for r in rows if r.status == compliance_status]
    if baseline_id is not None:
        rows = [r for r in rows if r.baseline_id == baseline_id]
    return ComplianceReport(summary={s: summary.get(s, 0) for s in Compliance}, devices=rows)


# --- baselines -------------------------------------------------------------------------


async def _with_counts(db: DbSession, only_id: int | None = None) -> list[BaselineOut]:
    """Baselines with how many devices they apply to and how many of those are behind."""
    baselines = await _baselines(db)
    results = [evaluate(d, baselines) for d in await db.scalars(select(Device))]
    out = []
    for b in baselines:
        if only_id is not None and b.id != only_id:
            continue
        mine = [r for r in results if r.baseline and r.baseline.id == b.id]
        out.append(
            BaselineOut.model_validate(b).model_copy(
                update={
                    "device_count": len(mine),
                    "non_compliant_count": sum(r.status == Compliance.NON_COMPLIANT for r in mine),
                }
            )
        )
    return out


async def _baseline_out(db: DbSession, baseline: FirmwareBaseline) -> BaselineOut:
    return (await _with_counts(db, only_id=baseline.id))[0]


async def _baseline_or_404(db: DbSession, baseline_id: int) -> FirmwareBaseline:
    baseline = await db.get(FirmwareBaseline, baseline_id)
    if baseline is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Baseline not found")
    return baseline


async def _commit(db: DbSession) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Baseline name already exists") from None


@router.get("/firmware/baselines", response_model=list[BaselineOut])
async def list_baselines(db: DbSession, _: CurrentUser) -> list[BaselineOut]:
    return await _with_counts(db)


@router.post(
    "/firmware/baselines",
    response_model=BaselineOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[can_manage],
)
async def create_baseline(db: DbSession, body: BaselineCreate) -> BaselineOut:
    baseline = FirmwareBaseline(**body.model_dump())
    db.add(baseline)
    await _commit(db)
    await db.refresh(baseline)
    return await _baseline_out(db, baseline)


@router.patch(
    "/firmware/baselines/{baseline_id}", response_model=BaselineOut, dependencies=[can_manage]
)
async def update_baseline(db: DbSession, baseline_id: int, body: BaselineUpdate) -> BaselineOut:
    baseline = await _baseline_or_404(db, baseline_id)
    for field, value in body.model_dump(exclude_unset=True).items():
        if field in ("name", "vendor", "approved_versions") and value is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field} cannot be empty")
        setattr(baseline, field, value)
    await _commit(db)
    await db.refresh(baseline)
    return await _baseline_out(db, baseline)


@router.delete(
    "/firmware/baselines/{baseline_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[can_manage],
)
async def delete_baseline(db: DbSession, baseline_id: int) -> Response:
    await db.delete(await _baseline_or_404(db, baseline_id))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
