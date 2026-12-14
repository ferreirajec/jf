import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.jobs.upgrade import NO_API_UPGRADE, upgrade_platforms

FILENAME = re.compile(r"^[\w.+\-]+$")
URL = re.compile(r"^(https?|s?ftp|tftp|scp)://\S+$", re.IGNORECASE)
MD5 = re.compile(r"^[0-9a-fA-F]{32}$")


class ImageFields(BaseModel):
    vendor: str | None = Field(default=None, min_length=1, max_length=64)
    platform: str | None = None
    model_pattern: str | None = Field(default=None, max_length=128)
    version: str | None = Field(default=None, min_length=1, max_length=64)
    filename: str | None = Field(default=None, min_length=1, max_length=255)
    source_url: str | None = Field(default=None, max_length=1024)
    size_bytes: int | None = Field(default=None, ge=1)
    md5: str | None = None
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("platform")
    @classmethod
    def _platform(cls, value: str | None) -> str | None:
        if value in NO_API_UPGRADE:
            raise ValueError(NO_API_UPGRADE[value])
        if value is not None and value not in upgrade_platforms():
            raise ValueError(f"must be one of {', '.join(upgrade_platforms())}")
        return value

    @field_validator("filename")
    @classmethod
    def _filename(cls, value: str | None) -> str | None:
        if value is not None and not FILENAME.match(value):
            raise ValueError("a file name only (letters, digits, . _ - +), without a path")
        return value

    @field_validator("source_url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is not None and not URL.match(value):
            raise ValueError("an http, https, ftp, sftp, tftp or scp URL")
        return value

    @field_validator("md5")
    @classmethod
    def _md5(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is not None and not MD5.match(value):
            raise ValueError("32 hexadecimal characters")
        return value.lower() if value else None

    @field_validator("model_pattern", "notes")
    @classmethod
    def _blank(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class ImageCreate(ImageFields):
    vendor: str = Field(min_length=1, max_length=64)
    platform: str
    version: str = Field(min_length=1, max_length=64)
    filename: str = Field(min_length=1, max_length=255)


class ImageUpdate(ImageFields):
    pass


class ImageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    vendor: str
    platform: str
    model_pattern: str | None
    version: str
    filename: str
    source_url: str | None
    size_bytes: int | None
    md5: str | None
    notes: str | None
    created_at: datetime
    updated_at: datetime


class ImageDeviceOut(BaseModel):
    device_id: int
    hostname: str
    vendor: str
    model: str | None
    site: str | None
    firmware_version: str | None
    ssh_platform: str | None
    eligible: bool
    reason: str | None
    up_to_date: bool
    busy_job_id: int | None


class UpgradeJobCreate(BaseModel):
    image_id: int
    device_ids: list[int] = Field(min_length=1, max_length=500)
    name: str | None = Field(default=None, max_length=200)
    reload: bool = True
    dry_run: bool = False
    copy_vrf: str | None = Field(default=None, pattern=r"^[\w\-]+$", max_length=32)
    concurrency: int = Field(default=1, ge=1, le=20)
    max_failures: int = Field(default=1, ge=0, le=500)
    scheduled_at: datetime | None = None
    window_end: datetime | None = None
    comment: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _unique(self) -> "UpgradeJobCreate":
        self.device_ids = list(dict.fromkeys(self.device_ids))
        return self


class JobActionIn(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


class JobRejectIn(BaseModel):
    comment: str = Field(min_length=3, max_length=2000)


class JobTargetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int | None
    hostname: str
    position: int
    status: str
    step: str | None
    message: str | None
    version_before: str | None
    version_after: str | None
    started_at: datetime | None
    finished_at: datetime | None


class JobTargetDetail(JobTargetOut):
    log: str


class JobEventOut(BaseModel):
    id: int
    action: str
    detail: str | None
    username: str | None
    created_at: datetime


class JobOut(BaseModel):
    id: int
    kind: str
    name: str
    status: str
    dry_run: bool
    params: dict
    image_id: int | None
    concurrency: int
    max_failures: int
    scheduled_at: datetime | None
    window_end: datetime | None
    comment: str | None
    created_by: str | None
    approved_by: str | None
    approved_at: datetime | None
    cancel_requested: bool
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    target_count: int
    target_status: dict[str, int]
    # What the current user may do now: approve, reject, cancel.
    actions: list[str]


class JobDetail(JobOut):
    targets: list[JobTargetDetail]
    events: list[JobEventOut]


class JobPage(BaseModel):
    items: list[JobOut]
    total: int


class JobSummary(BaseModel):
    by_status: dict[str, int]
    active: int
    awaiting_my_approval: int


class DeviceJobOut(BaseModel):
    job_id: int
    job_name: str
    job_status: str
    dry_run: bool
    status: str
    message: str | None
    version_before: str | None
    version_after: str | None
    created_at: datetime
    finished_at: datetime | None
