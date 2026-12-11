from fastapi import APIRouter, Response, status
from sqlalchemy import delete, select

from app.api.deps import CurrentUser, DbSession, require_roles
from app.models import TopologyPosition
from app.models.user import Role
from app.schemas.topology import (
    PositionsIn,
    TopologyEdgeOut,
    TopologyLinkOut,
    TopologyNodeOut,
    TopologyOut,
)
from app.topology import Node, build_topology

router = APIRouter(prefix="/topology", tags=["topology"])

# Same roles that may edit devices; the layout is shared by everyone.
can_arrange = require_roles(Role.OPERATOR, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER)


def _node_out(node: Node) -> TopologyNodeOut:
    out = TopologyNodeOut(
        id=node.id,
        kind=node.kind,
        label=node.label,
        management_ip=node.management_ip,
        platform=node.platform,
        description=node.description,
        x=node.x,
        y=node.y,
    )
    if node.device is not None:
        d = node.device
        out = out.model_copy(
            update={
                "device_id": d.id,
                "vendor": d.vendor,
                "model": d.model,
                "device_type": d.device_type,
                "status": d.status,
                "health_status": d.health_status,
                "site": d.site,
                "description": d.sys_description,
            }
        )
    return out


@router.get("", response_model=TopologyOut)
async def get_topology(
    db: DbSession, _: CurrentUser, site: str | None = None, external: bool = True
) -> TopologyOut:
    topology = await build_topology(db, site=site or None, include_external=external)
    return TopologyOut(
        nodes=[_node_out(n) for n in topology.nodes],
        edges=[
            TopologyEdgeOut(
                id=e.id,
                source=e.source,
                target=e.target,
                links=[
                    TopologyLinkOut(
                        source_port=link.source_port,
                        target_port=link.target_port,
                        protocols=sorted(link.protocols),
                        confirmed=link.confirmed,
                    )
                    for link in e.links
                ],
            )
            for e in topology.edges
        ],
        sites=topology.sites,
    )


@router.put("/positions", status_code=status.HTTP_204_NO_CONTENT, dependencies=[can_arrange])
async def save_positions(db: DbSession, body: PositionsIn) -> Response:
    wanted = {p.key: p for p in body.positions}
    existing = {
        p.key: p
        for p in await db.scalars(select(TopologyPosition).where(TopologyPosition.key.in_(wanted)))
    }
    for key, p in wanted.items():
        row = existing.get(key)
        if row is None:
            db.add(TopologyPosition(key=key, x=p.x, y=p.y))
        else:
            row.x, row.y = p.x, p.y
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/positions", status_code=status.HTTP_204_NO_CONTENT, dependencies=[can_arrange])
async def reset_positions(db: DbSession) -> Response:
    await db.execute(delete(TopologyPosition))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
