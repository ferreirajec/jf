"""Compute inventory (read-only): clusters, hypervisor hosts, VMs, datastores and networks
from the last discovery of each virtualisation manager, and how they are wired to the
network, the SAN and the storage arrays."""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import Select, String, cast, func, or_, select

from app.api.deps import CurrentUser, DbSession
from app.compute import connections, hci
from app.compute.drivers import HCI_PLATFORMS, compute_platforms
from app.core.config import get_settings
from app.models import (
    ComputeCluster,
    ComputeDatastore,
    ComputeHost,
    ComputeNetwork,
    ComputeVm,
    Device,
    HciCluster,
    HciDatastore,
    HciHost,
)
from app.schemas.compute import (
    ClusterOut,
    ComputeSummary,
    ConnectionOut,
    DatastoreOut,
    HciClusterOut,
    HciDatastoreOut,
    HciFederation,
    HciFinding,
    HciHostOut,
    HciOverview,
    HostOut,
    ManagerSummary,
    NetworkOut,
    VmList,
    VmOut,
)

router = APIRouter(prefix="/compute", tags=["compute"])
Q = Annotated[str | None, Query(max_length=128)]


async def _managers(db: DbSession) -> dict[int, str]:
    rows = await db.execute(
        select(Device.id, Device.hostname).where(Device.api_platform.in_(compute_platforms()))
    )
    return dict(rows.all())


def _scoped(query: Select, model, device_id: int | None, datacenter: str | None) -> Select:
    if device_id is not None:
        query = query.where(model.device_id == device_id)
    if datacenter:
        query = query.where(model.datacenter == datacenter)
    return query


def _like(q: str) -> str:
    return f"%{q.strip().lower()}%"


def _out(schema, row, managers: dict[int, str], **extra):
    out = schema.model_validate(row)
    out.manager = managers.get(row.device_id)
    for key, value in extra.items():
        setattr(out, key, value)
    return out


@router.get("/summary", response_model=ComputeSummary)
async def summary(db: DbSession, _: CurrentUser) -> ComputeSummary:
    devices = list(
        await db.scalars(
            select(Device)
            .where(Device.api_platform.in_(set(compute_platforms()) - HCI_PLATFORMS))
            .order_by(Device.hostname)
        )
    )

    async def per_device(model, *conditions) -> dict[int, int]:
        query = select(model.device_id, func.count()).group_by(model.device_id)
        if conditions:
            query = query.where(*conditions)
        return dict((await db.execute(query)).all())

    clusters = await per_device(ComputeCluster)
    hosts = await per_device(ComputeHost)
    vms = await per_device(ComputeVm, ComputeVm.template.is_(False))
    vms_on = await per_device(
        ComputeVm, ComputeVm.template.is_(False), ComputeVm.power_state == "on"
    )

    host_totals = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(ComputeHost.cpu_cores), 0),
                func.coalesce(func.sum(ComputeHost.memory_bytes), 0),
            )
        )
    ).one()
    hosts_maintenance = await db.scalar(
        select(func.count()).where(ComputeHost.maintenance.is_(True))
    )
    hosts_disconnected = await db.scalar(
        select(func.count()).where(
            ComputeHost.connection_state.is_not(None),
            ComputeHost.connection_state != "connected",
        )
    )
    vm_totals = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(ComputeVm.memory_bytes), 0),
                func.coalesce(func.sum(ComputeVm.cpu_count), 0),
            ).where(ComputeVm.template.is_(False), ComputeVm.power_state == "on")
        )
    ).one()
    templates = await db.scalar(select(func.count()).where(ComputeVm.template.is_(True)))
    ds = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(ComputeDatastore.capacity_bytes), 0),
                func.coalesce(func.sum(ComputeDatastore.free_bytes), 0),
            )
        )
    ).one()
    return ComputeSummary(
        managers=[
            ManagerSummary(
                device_id=d.id,
                hostname=d.hostname,
                management_ip=d.management_ip,
                platform=d.api_platform,
                model=d.model,
                version=d.firmware_version,
                status=d.status,
                last_discovered_at=d.last_discovered_at,
                last_discovery_error=d.last_discovery_error,
                clusters=clusters.get(d.id, 0),
                hosts=hosts.get(d.id, 0),
                vms=vms.get(d.id, 0),
                vms_on=vms_on.get(d.id, 0),
            )
            for d in devices
        ],
        clusters=sum(clusters.values()),
        hosts=host_totals[0],
        hosts_maintenance=hosts_maintenance or 0,
        hosts_disconnected=hosts_disconnected or 0,
        vms=sum(vms.values()),
        vms_on=vm_totals[0],
        templates=templates or 0,
        cpu_cores=host_totals[1],
        memory_bytes=host_totals[2],
        vm_memory_bytes=vm_totals[1],
        vcpus=vm_totals[2],
        datastores=ds[0],
        datastore_capacity_bytes=ds[1],
        datastore_free_bytes=ds[2],
        networks=await db.scalar(select(func.count()).select_from(ComputeNetwork)) or 0,
    )


@router.get("/clusters", response_model=list[ClusterOut])
async def list_clusters(
    db: DbSession,
    _: CurrentUser,
    device_id: int | None = None,
    datacenter: str | None = None,
) -> list[ClusterOut]:
    query = _scoped(select(ComputeCluster), ComputeCluster, device_id, datacenter)
    rows = list(await db.scalars(query.order_by(ComputeCluster.name)))
    vm_counts = {
        (r[0], r[1]): r[2]
        for r in await db.execute(
            select(ComputeVm.device_id, ComputeVm.cluster, func.count())
            .where(ComputeVm.template.is_(False))
            .group_by(ComputeVm.device_id, ComputeVm.cluster)
        )
    }
    managers = await _managers(db)
    return [
        _out(ClusterOut, c, managers, vm_count=vm_counts.get((c.device_id, c.name), 0))
        for c in rows
    ]


@router.get("/hosts", response_model=list[HostOut])
async def list_hosts(
    db: DbSession,
    _: CurrentUser,
    device_id: int | None = None,
    datacenter: str | None = None,
    cluster: str | None = None,
    q: Q = None,
) -> list[HostOut]:
    query = _scoped(select(ComputeHost), ComputeHost, device_id, datacenter)
    if cluster:
        query = query.where(ComputeHost.cluster == cluster)
    if q:
        like = _like(q)
        query = query.where(
            or_(
                func.lower(ComputeHost.name).like(like),
                func.lower(ComputeHost.serial_number).like(like),
                func.lower(ComputeHost.model).like(like),
                ComputeHost.management_ip.like(like),
            )
        )
    rows = list(await db.scalars(query.order_by(ComputeHost.name)))
    servers = await connections.servers_for_hosts(db, rows)
    managers = await _managers(db)
    return [_out(HostOut, h, managers, server_device_id=servers.get(h.id)) for h in rows]


@router.get("/hosts/{host_id}", response_model=HostOut)
async def get_host(host_id: int, db: DbSession, _: CurrentUser) -> HostOut:
    host = await db.get(ComputeHost, host_id)
    if host is None:
        raise HTTPException(404, "Host not found")
    servers = await connections.servers_for_hosts(db, [host])
    return _out(HostOut, host, await _managers(db), server_device_id=servers.get(host.id))


@router.get("/vms", response_model=VmList)
async def list_vms(
    db: DbSession,
    _: CurrentUser,
    device_id: int | None = None,
    datacenter: str | None = None,
    cluster: str | None = None,
    host: str | None = None,
    datastore: str | None = None,
    network: str | None = None,
    power_state: Literal["on", "off", "suspended", "unknown"] | None = None,
    templates: bool = False,
    q: Q = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> VmList:
    query = _scoped(select(ComputeVm), ComputeVm, device_id, datacenter)
    query = query.where(ComputeVm.template.is_(templates))
    if cluster:
        query = query.where(ComputeVm.cluster == cluster)
    if host:
        query = query.where(ComputeVm.host == host)
    if power_state:
        query = query.where(ComputeVm.power_state == power_state)
    if q:
        like = _like(q)
        query = query.where(
            or_(
                func.lower(ComputeVm.name).like(like),
                func.lower(ComputeVm.guest_hostname).like(like),
                func.lower(ComputeVm.guest_os).like(like),
                func.lower(ComputeVm.uuid).like(like),
                # JSON lists as text: good enough to find an IP or a MAC
                func.lower(cast(ComputeVm.ip_addresses, String)).like(like),
                func.lower(cast(ComputeVm.nics, String)).like(like),
            )
        )
    query = query.order_by(ComputeVm.name, ComputeVm.id)
    managers = await _managers(db)
    if datastore or network:
        # Membership lives in JSON lists: filtered here, the same on SQLite and Postgres.
        rows = [
            v
            for v in await db.scalars(query)
            if (not datastore or datastore in (v.datastores or ()))
            and (not network or network in (v.networks or ()))
        ]
        total, page = len(rows), rows[offset : offset + limit]
    else:
        total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
        page = list(await db.scalars(query.limit(limit).offset(offset)))
    return VmList(items=[_out(VmOut, v, managers) for v in page], total=total)


@router.get("/vms/{vm_id}", response_model=VmOut)
async def get_vm(vm_id: int, db: DbSession, _: CurrentUser) -> VmOut:
    vm = await db.get(ComputeVm, vm_id)
    if vm is None:
        raise HTTPException(404, "Virtual machine not found")
    return _out(VmOut, vm, await _managers(db))


@router.get("/datastores", response_model=list[DatastoreOut])
async def list_datastores(
    db: DbSession,
    _: CurrentUser,
    device_id: int | None = None,
    datacenter: str | None = None,
    q: Q = None,
) -> list[DatastoreOut]:
    query = _scoped(select(ComputeDatastore), ComputeDatastore, device_id, datacenter)
    if q:
        query = query.where(func.lower(ComputeDatastore.name).like(_like(q)))
    managers = await _managers(db)
    rows = await db.scalars(query.order_by(ComputeDatastore.name))
    return [_out(DatastoreOut, d, managers) for d in rows]


@router.get("/networks", response_model=list[NetworkOut])
async def list_networks(
    db: DbSession,
    _: CurrentUser,
    device_id: int | None = None,
    datacenter: str | None = None,
    q: Q = None,
) -> list[NetworkOut]:
    query = _scoped(select(ComputeNetwork), ComputeNetwork, device_id, datacenter)
    if q:
        query = query.where(func.lower(ComputeNetwork.name).like(_like(q)))
    managers = await _managers(db)
    rows = await db.scalars(query.order_by(ComputeNetwork.name))
    return [_out(NetworkOut, n, managers) for n in rows]


@router.get("/connections", response_model=list[ConnectionOut])
async def list_connections(
    db: DbSession,
    _: CurrentUser,
    device_id: int | None = None,
    kind: Literal["network", "san", "iscsi", "storage"] | None = None,
    host: str | None = None,
) -> list[ConnectionOut]:
    rows = await connections.build(db, device_id, kind)
    if host:
        rows = [c for c in rows if c.source == host]
    return [ConnectionOut.model_validate(c) for c in rows]


def _short(name: str | None) -> str:
    return (name or "").lower().split(".")[0]


@router.get("/hci", response_model=HciOverview)
async def hci_overview(db: DbSession, _: CurrentUser, device_id: int | None = None) -> HciOverview:
    """HPE SimpliVity federations: clusters, nodes, datastores and the checks on them
    (versions, Arbiter, virtual controllers, federation, storage and hardware)."""
    devices = list(
        await db.scalars(
            select(Device).where(Device.api_platform.in_(HCI_PLATFORMS)).order_by(Device.hostname)
        )
    )
    if device_id is not None:
        devices = [d for d in devices if d.id == device_id]
    ids = [d.id for d in devices]
    clusters = list(
        await db.scalars(
            select(HciCluster).where(HciCluster.device_id.in_(ids)).order_by(HciCluster.name)
        )
    )
    hosts = list(
        await db.scalars(select(HciHost).where(HciHost.device_id.in_(ids)).order_by(HciHost.name))
    )
    stores = list(
        await db.scalars(
            select(HciDatastore).where(HciDatastore.device_id.in_(ids)).order_by(HciDatastore.name)
        )
    )
    # The same nodes as hypervisor hosts of a virtualisation manager (HPE VM Essentials,
    # vCenter, Hyper-V): by name, short name or management address.
    compute = list(await db.scalars(select(ComputeHost)))
    by_name = {c.name.lower(): c for c in compute}
    by_short = {_short(c.name): c for c in compute}
    by_ip = {c.management_ip: c for c in compute if c.management_ip}
    names = {d.id: d.hostname for d in devices}
    settings = get_settings()
    warn = settings.storage_max_pool_usage_percent
    crit = settings.alert_pool_critical_percent

    federations = []
    for d in devices:
        mine = [h for h in hosts if h.device_id == d.id]
        findings = hci.checks(
            [c for c in clusters if c.device_id == d.id],
            mine,
            [s for s in stores if s.device_id == d.id],
            warn,
            crit,
        )
        federations.append(
            HciFederation(
                device_id=d.id,
                hostname=d.hostname,
                management_ip=d.management_ip,
                version=d.firmware_version,
                versions=sorted({h.version for h in mine if h.version}, key=hci.version_key),
                status=d.status,
                last_discovered_at=d.last_discovered_at,
                last_discovery_error=d.last_discovery_error,
                clusters=sum(1 for c in clusters if c.device_id == d.id),
                hosts=len(mine),
                errors=sum(f.severity == "error" for f in findings),
                warnings=sum(f.severity == "warning" for f in findings),
                checks=[HciFinding(**f.__dict__) for f in findings],
            )
        )

    def host_out(h: HciHost) -> HciHostOut:
        match = (
            by_name.get(h.name.lower())
            or by_short.get(_short(h.name))
            or by_ip.get(h.management_ip or "")
            or by_ip.get(h.name)
        )
        return HciHostOut.model_validate(h).model_copy(
            update={
                "federation": names.get(h.device_id),
                "compute_host_id": match.id if match else None,
                "compute_host": match.name if match else None,
            }
        )

    return HciOverview(
        federations=federations,
        clusters=[
            HciClusterOut.model_validate(c).model_copy(
                update={"federation": names.get(c.device_id)}
            )
            for c in clusters
        ],
        hosts=[host_out(h) for h in hosts],
        datastores=[
            HciDatastoreOut.model_validate(s).model_copy(
                update={"federation": names.get(s.device_id)}
            )
            for s in stores
        ],
    )
