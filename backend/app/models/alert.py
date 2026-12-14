import enum
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.crypto import decrypt_json, encrypt_json
from app.db.session import Base


class AlertSeverity(enum.StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return SEVERITY_RANK[self]


SEVERITY_RANK = {AlertSeverity.INFO: 0, AlertSeverity.WARNING: 1, AlertSeverity.CRITICAL: 2}


class AlertCategory(enum.StrEnum):
    COMPLIANCE = "compliance"  # firmware not in the baseline
    HEALTH = "health"  # sensors in warning or critical
    REACHABILITY = "reachability"  # the last discovery could not reach the device
    CAPACITY = "capacity"  # storage pool above the usage limit
    JOB = "job"  # job failed, or waiting for an approval
    SAN = "san"  # FC host or storage array logged in to a single fabric
    HCI = "hci"  # SimpliVity: version, Arbiter, virtual controller, federation or storage
    VLAN = "vlan"  # a host NIC's VLANs not carried by the switch port it is plugged into
    READINESS = "readiness"  # the last update-readiness checks of an array found errors


class AlertStatus(enum.StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"  # seen by someone; still active
    RESOLVED = "resolved"


ACTIVE_ALERT_STATUSES = (AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED)


class Alert(Base):
    """A condition worth someone's attention. Most alerts are raised and resolved by the
    periodic evaluation (``key`` names the condition: one active alert per key); a failed
    job's alert stays until someone resolves it."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(255), index=True)
    category: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default=AlertStatus.OPEN, index=True)
    device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), index=True
    )
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    hostname: Mapped[str | None] = mapped_column(String(255))  # kept if the device is deleted
    title: Mapped[str] = mapped_column(String(255))
    detail: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[str | None] = mapped_column(String(64))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(64))  # None: resolved by itself


class ChannelKind(enum.StrEnum):
    EMAIL = "email"
    WEBHOOK = "webhook"


class WebhookFormat(enum.StrEnum):
    GENERIC = "generic"  # JSON with the alerts, plus a "text" summary
    SLACK = "slack"  # Slack incoming webhook (also Mattermost, Rocket.Chat)
    TEAMS = "teams"  # Microsoft Teams workflow webhook (Adaptive Card)


class NotificationChannel(Base):
    """Where alerts are sent. E-mail goes through the SMTP server of the settings; a
    webhook URL often carries a token, so it is stored encrypted."""

    __tablename__ = "notification_channels"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(default=True)
    min_severity: Mapped[str] = mapped_column(String(16), default=AlertSeverity.WARNING)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)  # empty: all
    notify_resolved: Mapped[bool] = mapped_column(default=True)
    recipients: Mapped[list[str]] = mapped_column(JSON, default=list)  # e-mail addresses
    webhook_format: Mapped[str | None] = mapped_column(String(16))
    secret: Mapped[str | None] = mapped_column(Text)  # encrypted {"url": ...}
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def webhook_url(self) -> str | None:
        return decrypt_json(self.secret).get("url") if self.secret else None

    @webhook_url.setter
    def webhook_url(self, value: str | None) -> None:
        self.secret = encrypt_json({"url": value}) if value else None
