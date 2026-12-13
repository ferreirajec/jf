"""The audit trail: what is recorded, with which secrets masked, and its retention."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import (
    Alert,
    AuditEvent,
    Credential,
    Device,
    FirmwareBaseline,
    FirmwareImage,
    Job,
    NotificationChannel,
    User,
)

logger = structlog.get_logger("dcm.audit")

MASK = "***"
# Request fields never stored: any key containing one of these.
SECRET_WORDS = (
    "password",
    "secret",
    "token",
    "private_key",
    "passphrase",
    "community",
    "webhook",
)
SECRET_KEYS = {"url"}  # the notification channel's webhook URL
MAX_DETAIL = 16_000  # characters of a request body kept

# Path prefix (after /api/v1) -> what the change is about; the longest that matches wins.
TARGET_TYPES = (
    "firmware/baselines",
    "firmware/images",
    "notification-channels",
    "storage/systems",
    "san/switches",
    "auth/users",
)
# How to name a target from its id, read before the change (a deleted row is gone after).
NAMES = {
    "devices": (Device, "hostname"),
    "storage/systems": (Device, "hostname"),
    "san/switches": (Device, "hostname"),
    "credentials": (Credential, "name"),
    "notification-channels": (NotificationChannel, "name"),
    "firmware/baselines": (FirmwareBaseline, "name"),
    "firmware/images": (FirmwareImage, "filename"),
    "alerts": (Alert, "title"),
    "jobs": (Job, "name"),
    "auth/users": (User, "username"),
}
NAME_FIELDS = ("hostname", "name", "username", "filename", "title")


def mask(value: Any) -> Any:
    """The value with every secret replaced by ***."""
    if isinstance(value, dict):
        return {
            k: (MASK if _secret(k) and v not in (None, "") else mask(v)) for k, v in value.items()
        }
    if isinstance(value, list):
        return [mask(v) for v in value]
    return value


def _secret(key: str) -> bool:
    k = key.lower()
    return k in SECRET_KEYS or any(word in k for word in SECRET_WORDS)


def target_of(path: str, prefix: str) -> tuple[str | None, int | None]:
    """``/api/v1/devices/12/discover`` -> ("devices", 12)."""
    rest = path[len(prefix) :].strip("/") if path.startswith(prefix) else path.strip("/")
    if not rest:
        return None, None
    kind = next((t for t in TARGET_TYPES if rest == t or rest.startswith(t + "/")), None)
    kind = kind or rest.split("/")[0]
    match = re.match(rf"^{re.escape(kind)}/(\d+)(?:/|$)", rest)
    return kind, int(match.group(1)) if match else None


async def name_of(db: AsyncSession, kind: str | None, target_id: int | None) -> str | None:
    if kind not in NAMES or target_id is None:
        return None
    model, column = NAMES[kind]
    if not hasattr(model, column):
        return None
    value = await db.scalar(select(getattr(model, column)).where(model.id == target_id))
    return str(value)[:255] if value is not None else None


def name_in(body: Any) -> str | None:
    if isinstance(body, dict):
        for key in NAME_FIELDS:
            if isinstance(body.get(key), str) and body[key]:
                return body[key][:255]
    return None


def outcome_of(status_code: int, action: str) -> str:
    if status_code < 400:
        return "success"
    if status_code == 403 or (status_code == 401 and action != "login"):
        return "denied"
    return "failure"


async def record(db: AsyncSession, event: AuditEvent) -> None:
    db.add(event)
    await db.commit()
    logger.info(
        "audit",
        user=event.username,
        action=event.action,
        outcome=event.outcome,
        status=event.status_code,
        target=f"{event.target_type}:{event.target_id or ''}",
        target_name=event.target_name,
        source_ip=event.source_ip,
    )


async def purge(db: AsyncSession, now: datetime | None = None) -> int:
    days = get_settings().audit_retention_days
    if days <= 0:
        return 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    result = await db.execute(delete(AuditEvent).where(AuditEvent.at < cutoff))
    await db.commit()
    return result.rowcount or 0
