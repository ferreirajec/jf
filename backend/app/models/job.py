"""Orchestrated jobs (firmware upgrades, storage provisioning) with an approval workflow."""

import enum
from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class JobKind(enum.StrEnum):
    FIRMWARE_UPGRADE = "firmware-upgrade"
    STORAGE = "storage-provision"


class JobStatus(enum.StrEnum):
    PENDING_APPROVAL = "pending-approval"
    SCHEDULED = "scheduled"  # approved, waiting for its start time
    QUEUED = "queued"  # handed to the worker
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"

    @property
    def is_active(self) -> bool:
        return self in ACTIVE_JOB_STATUSES

    @property
    def is_final(self) -> bool:
        return not self.is_active


ACTIVE_JOB_STATUSES = (
    JobStatus.PENDING_APPROVAL,
    JobStatus.SCHEDULED,
    JobStatus.QUEUED,
    JobStatus.RUNNING,
)


class TargetStatus(enum.StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"  # nothing to do, or not started (job stopped / window over)
    CANCELLED = "cancelled"


class FirmwareImage(Base):
    """A firmware image the devices copy from a file server (HTTP, HTTPS, SCP, FTP or
    TFTP URL). ``version`` is the version discovery reports once it runs."""

    __tablename__ = "firmware_images"

    id: Mapped[int] = mapped_column(primary_key=True)
    vendor: Mapped[str] = mapped_column(String(64))
    platform: Mapped[str] = mapped_column(String(32))  # Netmiko device type
    model_pattern: Mapped[str | None] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(64))
    filename: Mapped[str] = mapped_column(String(255))
    source_url: Mapped[str | None] = mapped_column(String(1024))  # None: already on flash
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    md5: Mapped[str | None] = mapped_column(String(32))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(24), index=True)
    # What runs, frozen when the job is created so the approver signs off on exactly
    # this (for upgrades: the image fields and the options).
    params: Mapped[dict] = mapped_column(JSON)
    image_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmware_images.id", ondelete="SET NULL")
    )
    dry_run: Mapped[bool] = mapped_column(default=False)
    concurrency: Mapped[int] = mapped_column(default=1)
    max_failures: Mapped[int] = mapped_column(default=1)  # 0 = never stop
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    comment: Mapped[str | None] = mapped_column(Text)

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Written by the runner while it works; a stale one means the worker died.
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JobTarget(Base):
    """One device of a job, with its progress and a transcript of the commands."""

    __tablename__ = "job_targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), index=True
    )
    hostname: Mapped[str] = mapped_column(String(255))  # kept if the device is deleted
    position: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(String(16), default=TargetStatus.PENDING)
    step: Mapped[str | None] = mapped_column(String(32))
    message: Mapped[str | None] = mapped_column(Text)
    version_before: Mapped[str | None] = mapped_column(String(64))
    version_after: Mapped[str | None] = mapped_column(String(64))
    log: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobEvent(Base):
    """Audit trail of a job: who created, approved, rejected or cancelled it, and when
    it ran."""

    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(24))
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
