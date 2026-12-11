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
    remote_device_id: int | None
    discovered_at: datetime


class DiscoverAllOut(BaseModel):
    queued: int


class PluginOut(BaseModel):
    name: str
    version: str
    vendor: str
    category: str
    capabilities: list[str]
    description: str
    enterprise_ids: list[int]
