"""Fibre Channel SAN: the stored view of the switches, their fabrics and a redundancy
report (is every host and every storage array logged in to two fabrics?)."""

from __future__ import annotations

import dataclasses
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Device, SanLogin, SanPort, SanSwitch, SanZone
from app.plugins.san import SanInventory


async def store_san(db: AsyncSession, device: Device, san: SanInventory) -> None:
    for model in (SanSwitch, SanPort, SanLogin, SanZone):
        await db.execute(delete(model).where(model.device_id == device.id))
    db.add(
        SanSwitch(
            device_id=device.id,
            switch_wwn=san.switch_wwn,
            domain_id=san.domain_id,
            zoneset=san.zoneset,
            fabrics=[dataclasses.asdict(f) for f in san.fabrics],
        )
    )
    for port in san.ports:
        db.add(SanPort(device_id=device.id, **dataclasses.asdict(port)))
    for login in san.logins:
        values = dataclasses.asdict(login)
        values.pop("fc4s", None)
        db.add(SanLogin(device_id=device.id, **values))
    for zone in san.zones:
        db.add(SanZone(device_id=device.id, **dataclasses.asdict(zone)))


# --- fabrics -------------------------------------------------------------------------------


@dataclass
class Fabric:
    key: str  # fabric WWN (principal switch), or "device:<id>" when the switch gave none
    name: str
    vsan: int | None
    switches: list[dict] = field(default_factory=list)  # {device_id, hostname, principal...}
    zoneset: str | None = None
    initiators: int = 0
    targets: int = 0
    logins: int = 0
    ports_online: int = 0
    ports_total: int = 0


def fabric_key(fabric_wwn: str | None, device_id: int) -> str:
    return fabric_wwn or f"device:{device_id}"


async def fabrics(db: AsyncSession) -> list[Fabric]:
    switches = list(await db.scalars(select(SanSwitch)))
    ids = [s.device_id for s in switches]
    devices = {d.id: d for d in await db.scalars(select(Device).where(Device.id.in_(ids)))}
    out: dict[str, Fabric] = {}
    for sw in switches:
        device = devices.get(sw.device_id)
        if device is None:
            continue  # being deleted (SQLite in the tests does not cascade)
        for f in sw.fabrics or [{"fabric_wwn": None, "vsan": None}]:
            key = fabric_key(f.get("fabric_wwn"), sw.device_id)
            fabric = out.setdefault(
                key, Fabric(key=key, name=f.get("fabric_name") or "", vsan=f.get("vsan"))
            )
            fabric.name = fabric.name or f.get("fabric_name") or ""
            fabric.zoneset = fabric.zoneset or sw.zoneset
            fabric.switches.append(
                {
                    "device_id": sw.device_id,
                    "hostname": device.hostname,
                    "model": device.model,
                    "firmware_version": device.firmware_version,
                    "principal": bool(f.get("principal")),
                    "domain_id": f.get("domain_id"),
                    "switch_wwn": f.get("switch_wwn"),
                }
            )
    logins = list(await db.scalars(select(SanLogin)))
    for login in logins:
        fabric = out.get(fabric_key(login.fabric, login.device_id))
        if fabric is None:
            continue
        fabric.logins += 1
        fabric.initiators += "initiator" in login.kind
        fabric.targets += "target" in login.kind
    by_device: dict[int, list[SanPort]] = defaultdict(list)
    for port in await db.scalars(select(SanPort)):
        by_device[port.device_id].append(port)
    for fabric in out.values():
        for sw in fabric.switches:
            ports = [
                p
                for p in by_device[sw["device_id"]]
                if fabric.vsan is None or p.vsan in (None, fabric.vsan)
            ]
            fabric.ports_total += len(ports)
            fabric.ports_online += sum(1 for p in ports if p.online)
    for fabric in out.values():
        if not fabric.name:
            principal = next((s for s in fabric.switches if s["principal"]), fabric.switches[0])
            fabric.name = principal["hostname"] + (f" VSAN {fabric.vsan}" if fabric.vsan else "")
        elif fabric.vsan:
            fabric.name += f" VSAN {fabric.vsan}"
    # Fabrics without logins (VSAN 1 left unused on an MDS) are not worth a card.
    return sorted(
        (f for f in out.values() if f.logins or f.vsan is None), key=lambda f: f.name.lower()
    )


# --- redundancy ----------------------------------------------------------------------------

# Suffixes that tell apart the HBA ports of one host in aliases: esx01_hba0, esx01-fabA,
# db01_p1, srv_A, host1_port2, ontap01_0e (port names of arrays).
SUFFIX = re.compile(
    r"([_\-.](?:hba|port|p|fab(?:ric)?|f|path|vmhba|wwpn|pwwn|lpfc|qla|host)?[_\-]?"
    r"(?:[0-9]+[a-z]?|[ab]|left|right|red|blue))$",
    re.IGNORECASE,
)


def host_of(login: SanLogin) -> str | None:
    """The host behind an initiator: Emulex/QLogic drivers put ``HN:name`` in the
    symbolic name; otherwise the alias without its port suffix."""
    hn = re.search(r"\bHN:(\S+)", login.symbolic or "")
    if hn:
        return hn.group(1).split(".")[0].lower()
    if login.alias:
        base = SUFFIX.sub("", login.alias)
        return (base or login.alias).lower()
    return None


def _symbolic_name(login: SanLogin) -> str | None:
    """``NetApp FAS8300 (ontap-01)`` -> ``ontap-01``."""
    match = re.search(r"\(([^)]+)\)\s*$", login.symbolic or "")
    return match.group(1) if match else None


def _common_name(names: set[str]) -> str | None:
    """ontap01 + ontap02 -> ontap: the two nodes of one array."""
    if not names:
        return None
    if len(names) == 1:
        return next(iter(names))
    prefix = os.path.commonprefix(sorted(names)).rstrip("0123456789-_.")
    return prefix or sorted(names)[0]


@dataclass
class Redundancy:
    name: str
    kind: str  # host | storage
    fabrics: list[str]
    wwpns: list[str]
    status: str  # ok | single-fabric


async def redundancy(db: AsyncSession) -> tuple[list[Redundancy], list[str]]:
    """Hosts (grouped by name) and storage arrays (grouped by node WWN) and the fabrics
    they reach. Returns (groups, wwpns that could not be grouped)."""
    names = {f.key: f.name for f in await fabrics(db)}
    groups: dict[tuple[str, str], dict] = {}
    ungrouped: list[str] = []
    for login in await db.scalars(select(SanLogin)):
        fabric = names.get(fabric_key(login.fabric, login.device_id))
        if fabric is None:
            continue
        if "target" in login.kind:
            # The ports of one array share its node WWN (ONTAP: one per SVM).
            key = ("storage", login.wwnn or login.wwpn)
            name = SUFFIX.sub("", login.alias) if login.alias else _symbolic_name(login)
        else:
            host = host_of(login)
            if host is None:
                ungrouped.append(login.wwpn)
                continue
            key, name = ("host", host), host
        group = groups.setdefault(key, {"names": set(), "fabrics": set(), "wwpns": set()})
        if name:
            group["names"].add(name)
        group["fabrics"].add(fabric)
        group["wwpns"].add(login.wwpn)
    out = [
        Redundancy(
            name=_common_name(g["names"]) or key,
            kind=kind,
            fabrics=sorted(g["fabrics"]),
            wwpns=sorted(g["wwpns"]),
            status="ok" if len(g["fabrics"]) >= 2 else "single-fabric",
        )
        for (kind, key), g in groups.items()
    ]
    out.sort(key=lambda r: (r.status == "ok", r.kind, r.name))
    return out, sorted(set(ungrouped))


async def fabrics_of_wwpns(db: AsyncSession) -> dict[str, set[str]]:
    """WWPN -> names of the fabrics it is logged in to, for the storage readiness check."""
    names = {f.key: f.name for f in await fabrics(db)}
    out: dict[str, set[str]] = defaultdict(set)
    for login in await db.scalars(select(SanLogin)):
        name = names.get(fabric_key(login.fabric, login.device_id))
        if name:
            out[login.wwpn.lower()].add(name)
    return dict(out)
