"""Sending alerts: one message per channel and evaluation (a digest), by e-mail or webhook."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.evaluation import Changes, rank, utcnow
from app.core.config import get_settings
from app.models import Alert, ChannelKind, NotificationChannel, WebhookFormat

logger = structlog.get_logger("dcm.alerts")

LINES_SHOWN = 30  # alerts listed in one message
TEAMS_COLORS = {"critical": "Attention", "warning": "Warning", "info": "Default"}


class NotificationError(Exception):
    pass


@dataclass
class Item:
    event: str  # new | escalated | resolved | test
    alert: Alert


def wants(channel: NotificationChannel, alert: Alert) -> bool:
    if rank(alert.severity) < rank(channel.min_severity):
        return False
    return not channel.categories or alert.category in channel.categories


def items_for(channel: NotificationChannel, changes: Changes) -> list[Item]:
    items = [Item("new", a) for a in changes.opened if wants(channel, a)]
    items += [Item("escalated", a) for a in changes.escalated if wants(channel, a)]
    if channel.notify_resolved:
        items += [Item("resolved", a) for a in changes.resolved if wants(channel, a)]
    return items


def link(path: str = "/alerts") -> str | None:
    base = get_settings().public_url
    return base.rstrip("/") + path if base else None


def subject(items: list[Item]) -> str:
    if len(items) == 1:
        i = items[0]
        if i.event == "resolved":
            return f"[DCM] RESOLVED: {i.alert.title}"
        return f"[DCM] {i.alert.severity.upper()}: {i.alert.title}"
    raised = sum(1 for i in items if i.event != "resolved")
    resolved = len(items) - raised
    parts = [f"{raised} alert(s)"] if raised else []
    if resolved:
        parts.append(f"{resolved} resolved")
    return "[DCM] " + ", ".join(parts)


def line(item: Item) -> str:
    a = item.alert
    head = "RESOLVED" if item.event == "resolved" else a.severity.upper()
    if item.event == "escalated":
        head += " (worse)"
    return f"{head} - {a.title}"


def body(items: list[Item]) -> str:
    out = []
    for item in items[:LINES_SHOWN]:
        out.append(line(item))
        if item.alert.detail and item.event != "resolved":
            out.append(f"    {item.alert.detail}")
    if len(items) > LINES_SHOWN:
        out.append(f"... and {len(items) - LINES_SHOWN} more")
    url = link()
    if url:
        out += ["", f"Alerts: {url}"]
    return "\n".join(out) + "\n"


def payload(fmt: str, items: list[Item]) -> dict:
    title, text = subject(items), body(items)
    if fmt == WebhookFormat.SLACK:
        return {"text": f"*{title}*\n{text}"}
    if fmt == WebhookFormat.TEAMS:
        blocks: list[dict] = [
            {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True}
        ]
        for item in items[:LINES_SHOWN]:
            blocks.append(
                {
                    "type": "TextBlock",
                    "text": line(item),
                    "wrap": True,
                    "color": "Good"
                    if item.event == "resolved"
                    else TEAMS_COLORS.get(item.alert.severity, "Default"),
                    "spacing": "Small",
                }
            )
            if item.alert.detail and item.event != "resolved":
                blocks.append(
                    {
                        "type": "TextBlock",
                        "text": item.alert.detail,
                        "wrap": True,
                        "isSubtle": True,
                        "spacing": "None",
                    }
                )
        card: dict = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.4",
            "body": blocks,
        }
        if link():
            card["actions"] = [{"type": "Action.OpenUrl", "title": "Open alerts", "url": link()}]
        return {
            "type": "message",
            "attachments": [
                {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}
            ],
        }
    return {
        "source": "datacenter-manager",
        "title": title,
        "text": text,
        "url": link(),
        "alerts": [
            {
                "event": i.event,
                "id": i.alert.id,
                "key": i.alert.key,
                "category": i.alert.category,
                "severity": i.alert.severity,
                "status": i.alert.status,
                "title": i.alert.title,
                "detail": i.alert.detail,
                "hostname": i.alert.hostname,
                "device_id": i.alert.device_id,
                "job_id": i.alert.job_id,
                "first_seen_at": i.alert.first_seen_at.isoformat()
                if i.alert.first_seen_at
                else None,
            }
            for i in items
        ],
    }


def _send_mail(recipients: list[str], title: str, text: str) -> None:
    settings = get_settings()
    if not settings.smtp_host:
        raise NotificationError("no SMTP server configured (SMTP_HOST)")
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = ", ".join(recipients)
    message["Subject"] = title
    message.set_content(text)
    timeout = settings.notification_timeout_seconds
    context = ssl.create_default_context()
    if settings.smtp_security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, timeout=timeout, context=context
        )
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=timeout)
    with server:
        if settings.smtp_security == "starttls":
            server.starttls(context=context)
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password or "")
        server.send_message(message)


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=get_settings().notification_timeout_seconds)


async def send(channel: NotificationChannel, items: list[Item]) -> None:
    if channel.kind == ChannelKind.EMAIL:
        if not channel.recipients:
            raise NotificationError("no recipients")
        try:
            await asyncio.to_thread(_send_mail, channel.recipients, subject(items), body(items))
        except (OSError, smtplib.SMTPException) as exc:
            raise NotificationError(f"SMTP: {type(exc).__name__}: {exc}") from None
        return
    url = channel.webhook_url
    if not url:
        raise NotificationError("no webhook URL")
    async with http_client() as client:
        try:
            response = await client.post(
                url, json=payload(channel.webhook_format or WebhookFormat.GENERIC, items)
            )
        except httpx.HTTPError as exc:
            raise NotificationError(f"webhook: {type(exc).__name__}: {exc}") from None
    if response.status_code >= 400:
        raise NotificationError(
            f"webhook answered HTTP {response.status_code}: {response.text[:200]}"
        )


async def deliver(db: AsyncSession, channel: NotificationChannel, items: list[Item]) -> str | None:
    """Send and record the outcome on the channel. Returns the error, or None."""
    try:
        await send(channel, items)
    except NotificationError as exc:
        channel.last_error = str(exc)
        logger.warning("notification failed", channel=channel.name, error=str(exc))
    else:
        channel.last_sent_at = utcnow()
        channel.last_error = None
        logger.info("notification sent", channel=channel.name, alerts=len(items))
    await db.commit()
    return channel.last_error


async def notify(db: AsyncSession, changes: Changes) -> int:
    """Sends the changes to the enabled channels that want them. Returns messages sent."""
    if not changes:
        return 0
    channels = (
        await db.scalars(select(NotificationChannel).where(NotificationChannel.enabled.is_(True)))
    ).all()
    sent = 0
    for channel in channels:
        items = items_for(channel, changes)
        if items and await deliver(db, channel, items) is None:
            sent += 1
    return sent


def test_items() -> list[Item]:
    now = utcnow()
    alert = Alert(
        id=0,
        key="test",
        category="test",
        severity="info",
        status="open",
        title="Test notification from DataCenter Manager",
        detail="If you can read this, the channel works.",
        first_seen_at=now,
        last_seen_at=now,
    )
    return [Item("test", alert)]
