"""Fibre Channel SAN (read-only): fabrics, switches, ports, logins, active zoning and the
fabric redundancy of hosts and storage arrays, from the last discovery of the switches."""

import re
from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, or_, select

from app.api.deps import CurrentUser, DbSession
from app.models import Device, SanLogin, SanPort, SanSwitch, SanZone
from app.san.service import fabric_key, fabrics, redundancy
from app.schemas.san import (
    FabricOut,
    RedundancyOut,
    RedundancyReport,
    SanLoginOut,
    SanPortOut,
    SanSwitchDetail,
    SanSwitchOut,
    SanZoneOut,
)

router = APIRouter(prefix="/san", tags=["san"])
LIMIT = 500


def has_errors(port: SanPort) -> bool:
    return any((getattr(port, f) or 0) > 0 for f in ("crc_errors", "link_failures", "sync_losses"))


async def _fabric_names(db: DbSession) -> dict[str, str]:
    return {f.key: f.name for f in await fabrics(db)}


async def _switch_outs(db: DbSession, device_ids: list[int] | None = None) -> list[SanSwitchOut]:
    query = select(SanSwitch, Device).join(Device, Device.id == SanSwitch.device_id)
    if device_ids is not None:
        query = query.where(SanSwitch.device_id.in_(device_ids))
    rows = (await db.execute(query.order_by(Device.hostname))).all()
    ids = [sw.device_id for sw, _ in rows]
    ports: dict[int, list[SanPort]] = defaultdict(list)
    for port in await db.scalars(select(SanPort).where(SanPort.device_id.in_(ids))):
        ports[port.device_id].append(port)

    async def counts(model) -> dict[int, int]:
        result = await db.execute(
            select(model.device_id, func.count())
            .where(model.device_id.in_(ids))
            .group_by(model.device_id)
        )
        return dict(result.all())  # type: ignore[arg-type]

    logins, zones = await counts(SanLogin), await counts(SanZone)
    names = await _fabric_names(db)
    out = []
    for sw, device in rows:
        own = ports[sw.device_id]
        out.append(
            SanSwitchOut(
                device_id=device.id,
                hostname=device.hostname,
                management_ip=device.management_ip,
                vendor=device.vendor,
                model=device.model,
                firmware_version=device.firmware_version,
                status=device.status,
                switch_wwn=sw.switch_wwn,
                domain_id=sw.domain_id,
                zoneset=sw.zoneset,
                fabrics=sorted(
                    {
                        names[key]
                        for f in sw.fabrics
                        if (key := fabric_key(f.get("fabric_wwn"), sw.device_id)) in names
                    }
                ),
                ports_total=len(own),
                ports_online=sum(1 for p in own if p.online),
                ports_with_errors=sum(1 for p in own if has_errors(p)),
                logins=logins.get(sw.device_id, 0),
                zones=zones.get(sw.device_id, 0),
                discovered_at=sw.discovered_at,
            )
        )
    return out


@router.get("/fabrics", response_model=list[FabricOut])
async def list_fabrics(db: DbSession, _: CurrentUser) -> list[FabricOut]:
    return [FabricOut.model_validate(f, from_attributes=True) for f in await fabrics(db)]


@router.get("/switches", response_model=list[SanSwitchOut])
async def list_switches(db: DbSession, _: CurrentUser) -> list[SanSwitchOut]:
    return await _switch_outs(db)


def _zones_by_wwpn(zones: list[SanZone]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for zone in zones:
        for member in zone.members:
            out[member.lower()].append(zone.name)
    return out


async def _login_outs(db: DbSession, logins: list[SanLogin]) -> list[SanLoginOut]:
    ids = {lg.device_id for lg in logins}
    hosts = dict(
        (await db.execute(select(Device.id, Device.hostname).where(Device.id.in_(ids)))).all()
    )
    zones = _zones_by_wwpn(
        list(await db.scalars(select(SanZone).where(SanZone.device_id.in_(ids))))
    )
    names = await _fabric_names(db)
    return [
        SanLoginOut.model_validate(lg).model_copy(
            update={
                "hostname": hosts.get(lg.device_id),
                "fabric_name": names.get(fabric_key(lg.fabric, lg.device_id)),
                "zones": sorted(set(zones.get(lg.wwpn, []))),
            }
        )
        for lg in logins
    ]


@router.get("/switches/{device_id}", response_model=SanSwitchDetail)
async def get_switch(device_id: int, db: DbSession, _: CurrentUser) -> SanSwitchDetail:
    switches = await _switch_outs(db, [device_id])
    if not switches:
        raise HTTPException(404, "no SAN data for this device: discover it over SSH first")
    ports = list(await db.scalars(select(SanPort).where(SanPort.device_id == device_id)))
    ports.sort(key=lambda p: (p.index if p.index is not None else 1_000_000, _natural(p.name)))
    logins = list(
        await db.scalars(
            select(SanLogin).where(SanLogin.device_id == device_id).order_by(SanLogin.id)
        )
    )
    zones = list(
        await db.scalars(
            select(SanZone).where(SanZone.device_id == device_id).order_by(SanZone.name)
        )
    )
    return SanSwitchDetail(
        switch=switches[0],
        ports=[SanPortOut.model_validate(p) for p in ports],
        logins=await _login_outs(db, logins),
        zones=[
            SanZoneOut.model_validate(z).model_copy(update={"hostname": switches[0].hostname})
            for z in zones
        ],
    )


def _natural(name: str) -> tuple:
    """fc1/10 after fc1/9."""
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name) if p)


@router.get("/logins", response_model=list[SanLoginOut])
async def search_logins(
    db: DbSession,
    _: CurrentUser,
    q: Annotated[str | None, Query(max_length=128)] = None,
    kind: Annotated[str | None, Query(pattern="^(initiator|target)$")] = None,
) -> list[SanLoginOut]:
    """Where is this WWPN / alias / host logged in?"""
    query = select(SanLogin)
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(SanLogin.wwpn).like(like),
                func.lower(SanLogin.wwnn).like(like),
                func.lower(SanLogin.alias).like(like),
                func.lower(SanLogin.symbolic).like(like),
            )
        )
    if kind:
        query = query.where(SanLogin.kind.contains(kind))
    logins = list(await db.scalars(query.order_by(SanLogin.wwpn).limit(LIMIT)))
    return await _login_outs(db, logins)


@router.get("/zones", response_model=list[SanZoneOut])
async def search_zones(
    db: DbSession, _: CurrentUser, q: Annotated[str | None, Query(max_length=128)] = None
) -> list[SanZoneOut]:
    zones = list(await db.scalars(select(SanZone).order_by(SanZone.name)))
    if q:
        needle = q.strip().lower()
        zones = [
            z for z in zones if needle in z.name.lower() or any(needle in m for m in z.members)
        ]
    hosts = dict((await db.execute(select(Device.id, Device.hostname))).all())
    return [
        SanZoneOut.model_validate(z).model_copy(update={"hostname": hosts.get(z.device_id)})
        for z in zones[:LIMIT]
    ]


@router.get("/redundancy", response_model=RedundancyReport)
async def get_redundancy(db: DbSession, _: CurrentUser) -> RedundancyReport:
    groups, ungrouped = await redundancy(db)
    return RedundancyReport(
        fabrics=len(await fabrics(db)),
        groups=[RedundancyOut.model_validate(g, from_attributes=True) for g in groups],
        ungrouped=ungrouped,
    )
