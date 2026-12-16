from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.discovery import RunStatus


class DiscoveryRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int
    status: RunStatus
    trigger: str
    plugin: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class SwitchPortOut(BaseModel):
    name: str
    mode: str | None
    access_vlan: int | None
    native_vlan: int | None
    allowed_vlans: str | None
    voice_vlan: int | None
    mac_count: int = 0
    neighbor: str | None = None  # LLDP/CDP: "esx01 vmnic0"
    hosts: list[str] = []  # hypervisor host NICs plugged in here: "esx01 vmnic0"
    host_vlans: list[str] = []  # the VLANs those NICs use
    issues: list[str] = []


class MacEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mac: str
    port: str
    vlan: int | None
    static: bool


class NeighborOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    local_port: str | None
    remote_system_name: str | None
    remote_port: str | None
    remote_port_description: str | None
    remote_chassis_id: str | None
    remote_management_ip: str | None
    remote_system_description: str | None
    remote_platform: str | None
    protocol: str
    remote_device_id: int | None
    discovered_at: datetime


class DiscoverAllOut(BaseModel):
    queued: int


class HealthSensorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    name: str
    status: str
    source: str
    value: float | None
    unit: str | None
    threshold_warning: float | None
    threshold_critical: float | None
    collected_at: datetime


class DeviceHealthOut(BaseModel):
    status: str
    checked_at: datetime | None
    sensors: list[HealthSensorOut]


class HealthSummaryOut(BaseModel):
    ok: int
    warning: int
    critical: int
    unknown: int


class PluginOut(BaseModel):
    name: str
    protocol: str
    version: str
    vendor: str
    category: str
    capabilities: list[str]
    description: str
    enterprise_ids: list[int]
    platforms: list[str] = []


class ConnectionStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    ok: bool
    detail: str


class ConnectionTestOut(BaseModel):
    """One method (SNMP, SSH or API) of a connection test."""

    model_config = ConfigDict(from_attributes=True)

    method: str
    credential: str
    target: str
    ok: bool
    steps: list[ConnectionStepOut]
    duration_ms: int
