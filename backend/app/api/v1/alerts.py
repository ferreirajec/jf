"""Alerts, and the channels they are sent to."""

from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError

from app.alerts.evaluation import evaluate_alerts, is_event, utcnow
from app.alerts.notify import deliver, notify, test_items
from app.api.deps import CurrentUser, DbSession, require_roles
from app.models import (
    ACTIVE_ALERT_STATUSES,
    Alert,
    AlertStatus,
    ChannelKind,
    NotificationChannel,
    WebhookFormat,
)
from app.models.user import Role, User
from app.schemas.alert import (
    AlertList,
    AlertOut,
    AlertSummary,
    ChannelCreate,
    ChannelOut,
    ChannelTestOut,
    ChannelUpdate,
    EvaluationOut,
)

router = APIRouter(tags=["alerts"])

can_handle = require_roles(
    Role.OPERATOR, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER, Role.AUTOMATION
)
admin_only = require_roles()
SEVERITY_ORDER = case({"critical": 0, "warning": 1, "info": 2}, value=Alert.severity, else_=3)


def _alert_out(alert: Alert) -> AlertOut:
    out = AlertOut.model_validate(alert)
    out.can_resolve = is_event(alert.key) and alert.status != AlertStatus.RESOLVED
    return out


@router.get("/alerts", response_model=AlertList)
async def list_alerts(
    db: DbSession,
    _: CurrentUser,
    state: Annotated[
        Literal["active", "open", "acknowledged", "resolved", "all"], Query(alias="status")
    ] = "active",
    category: str | None = None,
    severity: str | None = None,
    device_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AlertList:
    query = select(Alert)
    if state == "active":
        query = query.where(Alert.status.in_(ACTIVE_ALERT_STATUSES))
    elif state != "all":
        query = query.where(Alert.status == state)
    if category:
        query = query.where(Alert.category == category)
    if severity:
        query = query.where(Alert.severity == severity)
    if device_id is not None:
        query = query.where(Alert.device_id == device_id)
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    if state == "resolved":
        query = query.order_by(Alert.resolved_at.desc(), Alert.id.desc())
    else:
        query = query.order_by(
            case((Alert.status == AlertStatus.RESOLVED, 1), else_=0),
            SEVERITY_ORDER,
            Alert.first_seen_at.desc(),
            Alert.id.desc(),
        )
    rows = (await db.scalars(query.limit(limit).offset(offset))).all()
    return AlertList(items=[_alert_out(a) for a in rows], total=total)


@router.get("/alerts/summary", response_model=AlertSummary)
async def alert_summary(db: DbSession, _: CurrentUser) -> AlertSummary:
    rows = await db.execute(
        select(Alert.severity, Alert.status, func.count())
        .where(Alert.status.in_(ACTIVE_ALERT_STATUSES))
        .group_by(Alert.severity, Alert.status)
    )
    counts = {"critical": 0, "warning": 0, "info": 0, "open": 0}
    for severity, state, n in rows.all():
        counts[severity] = counts.get(severity, 0) + n
        if state == AlertStatus.OPEN:
            counts["open"] += n
    return AlertSummary(**counts)


async def _alert(db: DbSession, alert_id: int) -> Alert:
    alert = await db.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Alert not found")
    return alert


@router.post("/alerts/{alert_id}/acknowledge", response_model=AlertOut)
async def acknowledge(db: DbSession, alert_id: int, user: User = can_handle) -> AlertOut:
    alert = await _alert(db, alert_id)
    if alert.status != AlertStatus.OPEN:
        raise HTTPException(status.HTTP_409_CONFLICT, f"The alert is {alert.status}")
    alert.status = AlertStatus.ACKNOWLEDGED
    alert.acknowledged_at = utcnow()
    alert.acknowledged_by = user.username
    await db.commit()
    return _alert_out(alert)


@router.post("/alerts/{alert_id}/resolve", response_model=AlertOut)
async def resolve(db: DbSession, alert_id: int, user: User = can_handle) -> AlertOut:
    alert = await _alert(db, alert_id)
    if alert.status == AlertStatus.RESOLVED:
        raise HTTPException(status.HTTP_409_CONFLICT, "The alert is already resolved")
    if not is_event(alert.key):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This alert resolves by itself when its condition clears; acknowledge it instead",
        )
    alert.status = AlertStatus.RESOLVED
    alert.resolved_at = utcnow()
    alert.resolved_by = user.username
    await db.commit()
    return _alert_out(alert)


@router.post("/alerts/evaluate", response_model=EvaluationOut)
async def evaluate_now(db: DbSession, _: User = admin_only) -> EvaluationOut:
    """Runs the evaluation now (the worker does it every ALERT_EVALUATION_SECONDS)."""
    changes = await evaluate_alerts(db)
    sent = await notify(db, changes)
    return EvaluationOut(
        opened=len(changes.opened),
        escalated=len(changes.escalated),
        resolved=len(changes.resolved),
        notifications=sent,
    )


# --- notification channels ---------------------------------------------------------------


def _channel_out(channel: NotificationChannel) -> ChannelOut:
    out = ChannelOut.model_validate(channel)
    url = channel.webhook_url if channel.secret else None
    out.has_webhook_url = bool(url)
    out.webhook_host = urlsplit(url).hostname if url else None
    return out


def _check(channel: NotificationChannel) -> None:
    if channel.kind == ChannelKind.EMAIL and not channel.recipients:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Give at least one recipient")
    if channel.kind == ChannelKind.WEBHOOK and not channel.secret:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Give the webhook URL")


async def _channel(db: DbSession, channel_id: int) -> NotificationChannel:
    channel = await db.get(NotificationChannel, channel_id)
    if channel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found")
    return channel


async def _commit(db: DbSession) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Channel name already exists") from None


@router.get("/notification-channels", response_model=list[ChannelOut])
async def list_channels(db: DbSession, _: User = admin_only) -> list[ChannelOut]:
    rows = await db.scalars(select(NotificationChannel).order_by(NotificationChannel.name))
    return [_channel_out(c) for c in rows.all()]


@router.post("/notification-channels", response_model=ChannelOut, status_code=201)
async def create_channel(db: DbSession, body: ChannelCreate, _: User = admin_only) -> ChannelOut:
    channel = NotificationChannel(
        name=body.name.strip(),
        kind=body.kind,
        enabled=body.enabled,
        min_severity=body.min_severity,
        categories=[str(c) for c in body.categories],
        notify_resolved=body.notify_resolved,
        recipients=body.recipients if body.kind == ChannelKind.EMAIL else [],
        webhook_format=(body.webhook_format or WebhookFormat.GENERIC)
        if body.kind == ChannelKind.WEBHOOK
        else None,
    )
    if body.kind == ChannelKind.WEBHOOK and body.webhook_url:
        channel.webhook_url = str(body.webhook_url)
    _check(channel)
    db.add(channel)
    await _commit(db)
    return _channel_out(channel)


@router.patch("/notification-channels/{channel_id}", response_model=ChannelOut)
async def update_channel(
    db: DbSession, channel_id: int, body: ChannelUpdate, _: User = admin_only
) -> ChannelOut:
    channel = await _channel(db, channel_id)
    data = body.model_dump(exclude_unset=True)
    url = data.pop("webhook_url", None)
    if "name" in data and data["name"]:
        data["name"] = data["name"].strip()
    if "categories" in data and data["categories"] is not None:
        data["categories"] = [str(c) for c in data["categories"]]
    for key, value in data.items():
        if value is not None:
            setattr(channel, key, value)
    if url and channel.kind == ChannelKind.WEBHOOK:
        channel.webhook_url = str(url)
    _check(channel)
    await _commit(db)
    return _channel_out(channel)


@router.delete("/notification-channels/{channel_id}", status_code=204)
async def delete_channel(db: DbSession, channel_id: int, _: User = admin_only) -> Response:
    await db.delete(await _channel(db, channel_id))
    await db.commit()
    return Response(status_code=204)


@router.post("/notification-channels/{channel_id}/test", response_model=ChannelTestOut)
async def test_channel(db: DbSession, channel_id: int, _: User = admin_only) -> ChannelTestOut:
    channel = await _channel(db, channel_id)
    error = await deliver(db, channel, test_items())
    return ChannelTestOut(ok=error is None, error=error)
