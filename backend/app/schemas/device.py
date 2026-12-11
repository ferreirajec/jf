from datetime import datetime
from ipaddress import IPv4Address, IPv6Address

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from app.models.device import DeviceStatus, DeviceType


class DeviceBase(BaseModel):
    hostname: str = Field(min_length=1, max_length=255)
    management_ip: IPv4Address | IPv6Address
    vendor: str = Field(min_length=1, max_length=64)
    model: str | None = None
    device_type: DeviceType
    firmware_version: str | None = None
    serial_number: str | None = None
    site: str | None = None
    rack: str | None = None

    @field_serializer("management_ip")
    def _ip(self, ip: IPv4Address | IPv6Address) -> str:
        return str(ip)


class DeviceCreate(DeviceBase):
    pass


class DeviceUpdate(BaseModel):
    hostname: str | None = Field(default=None, min_length=1, max_length=255)
    management_ip: IPv4Address | IPv6Address | None = None
    vendor: str | None = None
    model: str | None = None
    device_type: DeviceType | None = None
    status: DeviceStatus | None = None
    firmware_version: str | None = None
    serial_number: str | None = None
    site: str | None = None
    rack: str | None = None


class DeviceOut(DeviceBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: DeviceStatus
    created_at: datetime
    updated_at: datetime


class DevicePage(BaseModel):
    items: list[DeviceOut]
    total: int
