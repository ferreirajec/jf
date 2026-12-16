from datetime import datetime
from ipaddress import IPv4Address, IPv6Address

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from app.discovery.hostkeys import fingerprint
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
    credential_id: int | None = None
    snmp_port: int = Field(default=161, ge=1, le=65535)
    ssh_credential_id: int | None = None
    ssh_port: int = Field(default=22, ge=1, le=65535)
    ssh_platform: str | None = Field(default=None, max_length=32)
    ssh_legacy_algorithms: bool = False
    api_credential_id: int | None = None
    api_port: int = Field(default=443, ge=1, le=65535)
    api_platform: str | None = Field(default=None, max_length=32)
    api_verify_tls: bool = True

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
    credential_id: int | None = None
    snmp_port: int | None = Field(default=None, ge=1, le=65535)
    ssh_credential_id: int | None = None
    ssh_port: int | None = Field(default=None, ge=1, le=65535)
    ssh_platform: str | None = Field(default=None, max_length=32)
    ssh_legacy_algorithms: bool | None = None
    api_credential_id: int | None = None
    api_port: int | None = Field(default=None, ge=1, le=65535)
    api_platform: str | None = Field(default=None, max_length=32)
    api_verify_tls: bool | None = None


class DeviceOut(DeviceBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: DeviceStatus
    sys_name: str | None
    sys_description: str | None
    sys_object_id: str | None
    sys_location: str | None
    uptime_seconds: int | None
    discovery_plugin: str | None
    last_discovered_at: datetime | None
    last_discovery_error: str | None
    health_status: str
    health_checked_at: datetime | None
    ssh_host_key: str | None = None  # public key, "type base64"
    ssh_host_key_seen_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ssh_host_key_fingerprint(self) -> str | None:
        return fingerprint(self.ssh_host_key)


class DevicePage(BaseModel):
    items: list[DeviceOut]
    total: int
