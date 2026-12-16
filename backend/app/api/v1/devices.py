import re
from datetime import UTC, datetime
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, DbSession, require_roles
from app.discovery import queue
from app.discovery.conntest import target_of, test_target
from app.discovery.ssh import supported_platforms
from app.models import (
    Credential,
    CredentialKind,
    Device,
    DeviceNeighbor,
    DeviceStatus,
    DeviceType,
    DiscoveryRun,
    HealthSensor,
    MacEntry,
    SwitchPort,
)
from app.models.device import CREDENTIAL_COLUMNS, has_credentials
from app.models.discovery import RunStatus
from app.models.user import Role, User
from app.netnames import normalize_port
from app.schemas.device import DeviceCreate, DeviceOut, DevicePage, DeviceUpdate
from app.schemas.discovery import (
    ConnectionResultOut,
    ConnectionTestIn,
    ConnectionTestOut,
    DeviceHealthOut,
    DiscoverAllOut,
    DiscoveryRunOut,
    HealthSensorOut,
    HealthSummaryOut,
    MacEntryOut,
    NeighborOut,
    SwitchPortOut,
)
from app.storage.drivers import api_platforms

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


async def _check_credentials(db: DbSession, data: dict) -> None:
    """Each credential field takes its own kind: SNMP, SSH or API."""
    for field, kinds, expected in (
        ("credential_id", {CredentialKind.SNMP_V2C, CredentialKind.SNMP_V3}, "an SNMP"),
        ("ssh_credential_id", {CredentialKind.SSH}, "an SSH"),
        ("api_credential_id", {CredentialKind.API}, "an API"),
    ):
        credential_id = data.get(field)
        if credential_id is None:
            continue
        credential = await db.get(Credential, credential_id)
        if credential is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Credential does not exist")
        if credential.kind not in kinds:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field} must be {expected} credential"
            )
    api_platform = data.get("api_platform")
    if api_platform and api_platform not in api_platforms():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unsupported API platform; use one of {', '.join(api_platforms())}",
        )
    platform = data.get("ssh_platform")
    if platform and platform not in supported_platforms():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unsupported SSH platform; use one of {', '.join(supported_platforms())}",
        )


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
    health: Literal["ok", "warning", "critical", "unknown"] | None = None,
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
    if health:
        query = query.where(Device.health_status == health)

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(query.order_by(Device.hostname).limit(limit).offset(offset))
    return DevicePage(items=[DeviceOut.model_validate(d) for d in rows], total=total or 0)


@router.post(
    "", response_model=DeviceOut, status_code=status.HTTP_201_CREATED, dependencies=[can_write]
)
async def create_device(db: DbSession, body: DeviceCreate) -> Device:
    data = body.model_dump()
    await _check_credentials(db, data)
    data["management_ip"] = str(body.management_ip)
    device = Device(**data)
    db.add(device)
    await _commit(db)
    await db.refresh(device)
    return device


@router.get("/health-summary", response_model=HealthSummaryOut)
async def health_summary(db: DbSession, _: CurrentUser) -> HealthSummaryOut:
    rows = await db.execute(
        select(Device.health_status, func.count()).group_by(Device.health_status)
    )
    counts = {"ok": 0, "warning": 0, "critical": 0, "unknown": 0} | dict(rows.all())
    return HealthSummaryOut(**counts)


@router.get("/api-platforms", response_model=list[str])
async def list_api_platforms(_: CurrentUser) -> list[str]:
    return api_platforms()


@router.get("/ssh-platforms", response_model=list[str])
async def ssh_platforms(_: CurrentUser) -> list[str]:
    return supported_platforms()


@router.post("/discover-all", response_model=DiscoverAllOut, status_code=status.HTTP_202_ACCEPTED)
async def discover_all(db: DbSession, user: CurrentUser, _=can_discover) -> DiscoverAllOut:
    devices = await db.scalars(select(Device).where(has_credentials()))
    queued = 0
    for device in devices.all():
        await queue_discovery(db, device, "manual", user)
        queued += 1
    return DiscoverAllOut(queued=queued)


@router.get("/{device_id}", response_model=DeviceOut)
async def get_device(db: DbSession, _: CurrentUser, device_id: int) -> Device:
    return await _get_or_404(db, device_id)


NOT_NULL = ("snmp_port", "ssh_port", "api_port", "api_verify_tls", "ssh_legacy_algorithms")


@router.patch("/{device_id}", response_model=DeviceOut, dependencies=[can_write])
async def update_device(db: DbSession, device_id: int, body: DeviceUpdate) -> Device:
    device = await _get_or_404(db, device_id)
    data = body.model_dump(exclude_unset=True)
    await _check_credentials(db, data)
    for field, value in data.items():
        if field == "management_ip" and value is not None:
            value = str(value)
        if field in NOT_NULL and value is None:
            continue
        if field in ("management_ip", "ssh_port") and getattr(device, field) != value:
            # Another address is another SSH server: its key is learned again.
            _forget_host_key(device)
        setattr(device, field, value)
    await _commit(db)
    await db.refresh(device)
    return device


def _forget_host_key(device: Device) -> None:
    device.ssh_host_key = None
    device.ssh_host_key_seen_at = None


@router.delete("/{device_id}/ssh-host-key", response_model=DeviceOut, dependencies=[can_write])
async def forget_ssh_host_key(db: DbSession, device_id: int) -> Device:
    """Forget the stored SSH host key (device replaced or re-keyed): the next discovery
    learns it again (policy tofu) - with policy strict, nothing connects until it does."""
    device = await _get_or_404(db, device_id)
    _forget_host_key(device)
    await db.commit()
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
    if not any(getattr(device, c) for c in CREDENTIAL_COLUMNS):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Assign an SNMP, SSH or API credential to the device first",
        )
    return await queue_discovery(db, device, "manual", user)


@router.post("/{device_id}/connection-test", response_model=ConnectionTestOut)
async def test_connection(
    db: DbSession, device_id: int, body: ConnectionTestIn | None = None, _=can_discover
) -> ConnectionTestOut:
    """Try SNMP, SSH and API step by step with the device's settings, or with those given
    (the form before it is saved). Nothing is stored, the SSH host key included."""
    device = await _get_or_404(db, device_id)
    overrides = body.model_dump(exclude_unset=True) if body else {}
    for name in ("snmp_port", "ssh_port", "api_port", "api_verify_tls", "ssh_legacy_algorithms"):
        if overrides.get(name, 0) is None:
            del overrides[name]
    if overrides.get("management_ip") is None:
        overrides.pop("management_ip", None)
    await _check_credentials(db, overrides)
    target = target_of(device, overrides)
    if not any(getattr(target, c) for c in CREDENTIAL_COLUMNS):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Choose an SNMP, SSH or API credential to test",
        )
    results = await test_target(db, target)
    return ConnectionTestOut(
        ok=all(r.ok for r in results),
        tested_at=datetime.now(UTC),
        results=[ConnectionResultOut.model_validate(r) for r in results],
    )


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


def _natural(name: str | None) -> list:
    """``Ethernet1/2`` before ``Ethernet1/10``."""
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", name or "")]


@router.get("/{device_id}/switchports", response_model=list[SwitchPortOut])
async def list_switchports(db: DbSession, _: CurrentUser, device_id: int) -> list[SwitchPortOut]:
    """The switch's ports with their VLAN configuration, what is plugged in (LLDP/CDP and
    the hypervisor hosts) and whether the hosts' VLANs agree with the port."""
    from app.compute import connections

    await _get_or_404(db, device_id)
    ports = {
        normalize_port(p.name): SwitchPortOut(
            name=p.name,
            mode=p.mode,
            access_vlan=p.access_vlan,
            native_vlan=p.native_vlan,
            allowed_vlans=p.allowed_vlans,
            voice_vlan=p.voice_vlan,
        )
        for p in await db.scalars(select(SwitchPort).where(SwitchPort.device_id == device_id))
    }
    if not ports:
        return []
    for mac_port in await db.scalars(select(MacEntry.port).where(MacEntry.device_id == device_id)):
        if (port := ports.get(normalize_port(mac_port))) is not None:
            port.mac_count += 1
    for n in await db.scalars(select(DeviceNeighbor).where(DeviceNeighbor.device_id == device_id)):
        if (port := ports.get(normalize_port(n.local_port))) is not None and not port.neighbor:
            port.neighbor = " ".join(x for x in (n.remote_system_name, n.remote_port) if x)
    for c in await connections.build(db, kind="network"):
        if c.target_device_id != device_id:
            continue
        if (port := ports.get(normalize_port(c.target_port))) is None:
            continue
        port.hosts.append(f"{c.source} {c.source_port}")
        port.host_vlans = sorted(set(port.host_vlans) | set(c.vlans), key=_natural)
        port.issues += [i for i in c.issues if i not in port.issues]
    return sorted(ports.values(), key=lambda p: _natural(p.name))


@router.get("/{device_id}/mac-table", response_model=list[MacEntryOut])
async def list_mac_table(db: DbSession, _: CurrentUser, device_id: int) -> list[MacEntry]:
    await _get_or_404(db, device_id)
    rows = list(await db.scalars(select(MacEntry).where(MacEntry.device_id == device_id)))
    return sorted(rows, key=lambda e: (_natural(e.port), e.vlan or 0, e.mac))


# Worst first, then by kind and name.
_STATUS_ORDER = {"critical": 0, "warning": 1, "unknown": 2, "not-present": 3, "ok": 4}


@router.get("/{device_id}/health", response_model=DeviceHealthOut)
async def device_health(db: DbSession, _: CurrentUser, device_id: int) -> DeviceHealthOut:
    device = await _get_or_404(db, device_id)
    rows = await db.scalars(select(HealthSensor).where(HealthSensor.device_id == device_id))
    sensors = sorted(rows, key=lambda s: (_STATUS_ORDER.get(s.status, 9), s.kind, s.name))
    return DeviceHealthOut(
        status=device.health_status,
        checked_at=device.health_checked_at,
        sensors=[HealthSensorOut.model_validate(s) for s in sensors],
    )
