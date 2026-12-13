from datetime import datetime

from pydantic import BaseModel, ConfigDict


class FabricSwitchOut(BaseModel):
    device_id: int
    hostname: str
    model: str | None
    firmware_version: str | None
    principal: bool
    domain_id: int | None
    switch_wwn: str | None


class FabricOut(BaseModel):
    key: str
    name: str
    vsan: int | None
    zoneset: str | None
    switches: list[FabricSwitchOut]
    initiators: int
    targets: int
    logins: int
    ports_online: int
    ports_total: int


class SanSwitchOut(BaseModel):
    device_id: int
    hostname: str
    management_ip: str
    vendor: str | None
    model: str | None
    firmware_version: str | None
    status: str
    switch_wwn: str | None
    domain_id: int | None
    zoneset: str | None
    fabrics: list[str]
    ports_total: int
    ports_online: int
    ports_with_errors: int
    logins: int
    zones: int
    discovered_at: datetime | None


class SanPortOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    index: int | None
    state: str | None
    online: bool
    port_type: str | None
    speed: str | None
    wwpn: str | None
    vsan: int | None
    neighbor: str | None
    port_channel: str | None
    detail: str | None
    crc_errors: int | None
    link_failures: int | None
    sync_losses: int | None
    signal_losses: int | None


class SanLoginOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    device_id: int
    hostname: str | None = None
    fabric_name: str | None = None
    port: str | None
    wwpn: str
    wwnn: str | None
    fcid: str | None
    vsan: int | None
    kind: str
    alias: str | None
    symbolic: str | None
    vendor: str | None
    zones: list[str] = []


class SanZoneOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    device_id: int
    hostname: str | None = None
    zoneset: str | None
    name: str
    vsan: int | None
    members: list[str]


class SanSwitchDetail(BaseModel):
    switch: SanSwitchOut
    ports: list[SanPortOut]
    logins: list[SanLoginOut]
    zones: list[SanZoneOut]


class RedundancyOut(BaseModel):
    name: str
    kind: str
    fabrics: list[str]
    wwpns: list[str]
    status: str


class RedundancyReport(BaseModel):
    fabrics: int
    groups: list[RedundancyOut]
    ungrouped: list[str]
