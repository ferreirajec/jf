"""The audit trail (read only): admins and auditors."""

import csv
import io
import json
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import Select, func, or_, select

from app.api.deps import DbSession, require_roles
from app.models import AuditEvent
from app.models.user import Role
from app.schemas.audit import AuditEventOut, AuditList

router = APIRouter(prefix="/audit", tags=["audit"], dependencies=[require_roles(Role.AUDITOR)])
EXPORT_LIMIT = 100_000


def _filtered(
    user: str | None,
    action: str | None,
    outcome: str | None,
    target_type: str | None,
    target_id: int | None,
    since: datetime | None,
    until: datetime | None,
    q: str | None,
) -> Select:
    query = select(AuditEvent)
    if user:
        query = query.where(AuditEvent.username == user)
    if action:
        query = query.where(AuditEvent.action == action)
    if outcome:
        query = query.where(AuditEvent.outcome == outcome)
    if target_type:
        query = query.where(AuditEvent.target_type == target_type)
    if target_id is not None:
        query = query.where(AuditEvent.target_id == target_id)
    if since:
        query = query.where(AuditEvent.at >= since)
    if until:
        query = query.where(AuditEvent.at < until)
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(AuditEvent.target_name).like(like),
                func.lower(AuditEvent.path).like(like),
                func.lower(AuditEvent.username).like(like),
                func.lower(AuditEvent.action).like(like),
            )
        )
    return query


def _params(
    user: str | None = None,
    action: str | None = None,
    outcome: Literal["success", "failure", "denied"] | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
) -> Select:
    return _filtered(user, action, outcome, target_type, target_id, since, until, q)


Filtered = Annotated[Select, Depends(_params)]


@router.get("", response_model=AuditList)
async def list_audit(
    db: DbSession,
    query: Filtered,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditList:
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = await db.scalars(
        query.order_by(AuditEvent.at.desc(), AuditEvent.id.desc()).limit(limit).offset(offset)
    )
    return AuditList(items=[AuditEventOut.model_validate(r) for r in rows], total=total)


@router.get("/actions", response_model=list[str])
async def list_actions(db: DbSession) -> list[str]:
    rows = await db.scalars(select(AuditEvent.action).distinct().order_by(AuditEvent.action))
    return list(rows)


COLUMNS = (
    "at",
    "username",
    "role",
    "action",
    "outcome",
    "status_code",
    "method",
    "path",
    "target_type",
    "target_id",
    "target_name",
    "source_ip",
    "request_id",
    "detail",
)


@router.get("/export.csv")
async def export_audit(db: DbSession, query: Filtered) -> StreamingResponse:
    rows = (
        await db.scalars(query.order_by(AuditEvent.at, AuditEvent.id).limit(EXPORT_LIMIT))
    ).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for r in rows:
        writer.writerow(
            [
                r.at.isoformat() if r.at else "",
                *(getattr(r, c) if getattr(r, c) is not None else "" for c in COLUMNS[1:-1]),
                json.dumps(r.detail, ensure_ascii=False),
            ]
        )
    return StreamingResponse(
        iter([out.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit.csv"'},
    )
