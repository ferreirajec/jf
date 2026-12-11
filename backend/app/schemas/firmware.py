from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.firmware import Compliance
from app.models.device import DeviceType


class InventoryItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    category: str
    ent_index: int
    parent_index: int | None
    name: str | None
    description: str | None
    model: str | None
    serial_number: str | None
    hardware_rev: str | None
    firmware_rev: str | None
    software_rev: str | None
    manufacturer: str | None
    is_fru: bool | None
    port: str | None
    discovered_at: datetime


class FirmwareChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    previous_version: str | None
    new_version: str
    detected_at: datetime


class BaselineFields(BaseModel):
    vendor: str | None = Field(default=None, min_length=1, max_length=64)
    model_pattern: str | None = Field(default=None, max_length=128)
    device_type: DeviceType | None = None
    approved_versions: list[str] | None = Field(default=None, min_length=1, max_length=50)
    notes: str | None = None

    @field_validator("approved_versions")
    @classmethod
    def _clean_versions(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        cleaned = list(dict.fromkeys(s.strip() for s in v if s.strip()))
        if not cleaned:
            raise ValueError("at least one approved version is required")
        if any(len(s) > 64 for s in cleaned):
            raise ValueError("versions are at most 64 characters")
        return cleaned

    @field_validator("model_pattern")
    @classmethod
    def _blank_to_none(cls, v: str | None) -> str | None:
        return v.strip() or None if v is not None else None


class BaselineCreate(BaselineFields):
    name: str = Field(min_length=1, max_length=128)
    vendor: str = Field(min_length=1, max_length=64)
    approved_versions: list[str] = Field(min_length=1, max_length=50)


class BaselineUpdate(BaselineFields):
    name: str | None = Field(default=None, min_length=1, max_length=128)


class BaselineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    vendor: str
    model_pattern: str | None
    device_type: str | None
    approved_versions: list[str]
    notes: str | None
    created_at: datetime
    updated_at: datetime
    device_count: int = 0
    non_compliant_count: int = 0


class DeviceCompliance(BaseModel):
    device_id: int
    hostname: str
    vendor: str
    model: str | None
    device_type: str
    firmware_version: str | None
    status: Compliance
    baseline_id: int | None
    baseline_name: str | None
    target_version: str | None
    last_discovered_at: datetime | None


class ComplianceReport(BaseModel):
    summary: dict[Compliance, int]
    devices: list[DeviceCompliance]


class DeviceFirmware(BaseModel):
    compliance: DeviceCompliance
    history: list[FirmwareChangeOut]
