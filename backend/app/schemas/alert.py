from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from app.models import AlertCategory, AlertSeverity, ChannelKind, WebhookFormat


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    key: str
    category: str
    severity: str
    status: str
    device_id: int | None
    job_id: int | None
    hostname: str | None
    title: str
    detail: str | None
    first_seen_at: datetime
    last_seen_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by: str | None
    resolved_at: datetime | None
    resolved_by: str | None
    can_resolve: bool = False  # only alerts that do not resolve by themselves


class AlertList(BaseModel):
    items: list[AlertOut]
    total: int


class AlertSummary(BaseModel):
    """Active alerts (open or acknowledged) by severity, and how many are still open."""

    critical: int
    warning: int
    info: int
    open: int


class EvaluationOut(BaseModel):
    opened: int
    escalated: int
    resolved: int
    notifications: int


def _check_emails(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    out = [v.strip() for v in value if v.strip()]
    for v in out:
        local, _, domain = v.partition("@")
        if not local or not domain or " " in v or "@" in domain:
            raise ValueError(f"not an e-mail address: {v}")
    return out


class ChannelBase(BaseModel):
    enabled: bool = True
    min_severity: AlertSeverity = AlertSeverity.WARNING
    categories: list[AlertCategory] = []
    notify_resolved: bool = True
    recipients: list[str] = []
    webhook_format: WebhookFormat | None = None

    _emails = field_validator("recipients")(_check_emails)


class ChannelCreate(ChannelBase):
    name: str = Field(min_length=1, max_length=128)
    kind: ChannelKind
    webhook_url: HttpUrl | None = None


class ChannelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None
    min_severity: AlertSeverity | None = None
    categories: list[AlertCategory] | None = None
    notify_resolved: bool | None = None
    recipients: list[str] | None = None
    webhook_format: WebhookFormat | None = None
    webhook_url: HttpUrl | None = None  # omitted: unchanged

    _emails = field_validator("recipients")(_check_emails)


class ChannelOut(ChannelBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    kind: str
    has_webhook_url: bool = False
    webhook_host: str | None = None  # the URL itself (and its token) is never returned
    last_sent_at: datetime | None
    last_error: str | None
    created_at: datetime


class ChannelTestOut(BaseModel):
    ok: bool
    error: str | None
