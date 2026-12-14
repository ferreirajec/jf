import ipaddress
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.compute.base import norm_wwn

IQN = re.compile(r"^(iqn\.\d{4}-\d{2}\.[a-z0-9.\-]+(:\S+)?|eui\.[0-9a-f]{16})$", re.IGNORECASE)
OS_TYPES = ("linux", "windows", "vmware", "hyper_v", "aix", "solaris", "xen", "hpux")


class StorageJobCreate(BaseModel):
    device_id: int
    operation: Literal["create-volume", "resize-volume", "delete-volume"]
    svm: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=200)
    pool: str | None = Field(default=None, max_length=255)
    size_gib: float | None = Field(default=None, gt=0, le=1024 * 1024)
    protocol: Literal["nfs", "iscsi", "fc", "none"] = "none"
    nfs_clients: list[str] = Field(default_factory=list, max_length=50)
    initiators: list[str] = Field(default_factory=list, max_length=50)
    os_type: str = "linux"
    lun_size_gib: float | None = Field(default=None, gt=0, le=1024 * 1024)
    dry_run: bool = False
    scheduled_at: datetime | None = None
    window_end: datetime | None = None
    comment: str | None = Field(default=None, max_length=2000)

    @field_validator("nfs_clients")
    @classmethod
    def _clients(cls, value: list[str]) -> list[str]:
        clients = []
        for raw in value:
            item = raw.strip()
            if not item:
                continue
            try:
                clients.append(str(ipaddress.ip_network(item, strict=False)))
            except ValueError:
                raise ValueError(f"{item} is not an IP address or network") from None
        return list(dict.fromkeys(clients))

    @field_validator("initiators")
    @classmethod
    def _initiators(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item for raw in value if (item := raw.strip().lower())))

    @field_validator("os_type")
    @classmethod
    def _os_type(cls, value: str) -> str:
        if value not in OS_TYPES:
            raise ValueError(f"must be one of {', '.join(OS_TYPES)}")
        return value

    @model_validator(mode="after")
    def _required(self) -> "StorageJobCreate":
        if self.operation == "create-volume" and (not self.pool or not self.size_gib):
            raise ValueError("a new volume needs a pool (aggregate, CPG) and a size")
        if self.operation == "resize-volume" and not self.size_gib:
            raise ValueError("give the new size")
        for item in self.initiators if self.operation == "create-volume" else ():
            if self.protocol == "fc" and not norm_wwn(item):
                raise ValueError(f"{item} is not a Fibre Channel WWPN")
            if self.protocol == "iscsi" and not IQN.match(item):
                raise ValueError(f"{item} is not an iSCSI name (iqn.… or eui.…)")
        if self.operation == "create-volume" and self.protocol == "iscsi" and self.lun_size_gib:
            if self.size_gib and self.lun_size_gib > self.size_gib:
                raise ValueError("the LUN cannot be larger than its volume")
        return self


class PoolOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    state: str | None
    node: str | None
    size_bytes: int | None
    used_bytes: int | None
    available_bytes: int | None


class SvmOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    state: str | None
    protocols: list[str]
    interfaces: list[dict] = []


class VolumeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int
    hostname: str | None = None
    name: str
    state: str | None
    svm: str | None
    pool: str | None
    size_bytes: int | None
    used_bytes: int | None
    available_bytes: int | None
    nas_path: str | None
    export_policy: str | None
    is_svm_root: bool
    lun_count: int = 0
    busy_job_id: int | None = None


class LunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    state: str | None
    svm: str | None
    volume: str | None
    size_bytes: int | None
    os_type: str | None
    igroups: list[str]
    naa: str | None = None


class ReadinessBrief(BaseModel):
    """The latest checks of an array, as the Storage page lists it."""

    checked_at: datetime
    trigger: str
    ready: bool
    errors: int
    warnings: int
    summary: str
    failure: str | None = None


class StorageSystemOut(BaseModel):
    device_id: int
    hostname: str
    management_ip: str
    vendor: str | None
    model: str | None
    firmware_version: str | None
    site: str | None
    status: str
    api_platform: str | None
    has_api_credential: bool
    discovered_at: datetime | None
    pool_count: int
    svm_count: int
    volume_count: int
    lun_count: int
    size_bytes: int
    used_bytes: int
    available_bytes: int
    provisioned_bytes: int  # sum of the volume sizes
    readiness: ReadinessBrief | None = None  # the latest update-readiness checks


class StorageSummary(BaseModel):
    systems: list[StorageSystemOut]
    size_bytes: int
    used_bytes: int
    available_bytes: int
    provisioned_bytes: int
    volume_count: int
    lun_count: int
    active_jobs: int
    max_pool_usage_percent: float


class StorageSystemDetail(StorageSystemOut):
    pools: list[PoolOut]
    svms: list[SvmOut]
    volumes: list[VolumeOut]
    luns: list[LunOut]


class ReadinessCheckOut(BaseModel):
    area: str
    status: str  # ok | info | warning | error
    detail: str


class ReadinessOut(BaseModel):
    """Read-only checks of an array before an update (ONTAP, NimbleOS, WSAPI)."""

    device_id: int
    hostname: str
    checked_at: datetime
    trigger: str = "manual"  # manual | scheduled
    ready: bool
    errors: int = 0
    warnings: int = 0
    summary: str
    checks: list[ReadinessCheckOut]
    failure: str | None = None  # the array could not be read
