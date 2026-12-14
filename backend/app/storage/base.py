"""Storage data a driver reports, and the operations it offers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

GIB = 1024**3


class StorageError(Exception):
    """The array refused a request or could not be reached; the message says why."""


@dataclass
class PoolInfo:
    name: str
    uuid: str | None = None
    state: str | None = None
    node: str | None = None
    size_bytes: int | None = None
    used_bytes: int | None = None
    available_bytes: int | None = None


@dataclass
class SvmInfo:
    name: str
    uuid: str | None = None
    state: str | None = None
    protocols: list[str] = field(default_factory=list)
    # Data interfaces (LIFs): [{name, kind: ip|fc, address, wwpn, protocols, node, port}]
    interfaces: list[dict] = field(default_factory=list)


@dataclass
class VolumeInfo:
    name: str
    uuid: str | None = None
    state: str | None = None
    svm: str | None = None
    pool: str | None = None
    size_bytes: int | None = None
    used_bytes: int | None = None
    available_bytes: int | None = None
    nas_path: str | None = None
    export_policy: str | None = None
    is_svm_root: bool = False


@dataclass
class LunInfo:
    name: str  # path, e.g. /vol/db01/lun0
    uuid: str | None = None
    state: str | None = None
    svm: str | None = None
    volume: str | None = None
    size_bytes: int | None = None
    os_type: str | None = None
    serial_number: str | None = None
    igroups: list[str] = field(default_factory=list)  # initiator groups, or hosts (WSAPI)
    # The SCSI id a host sees ("naa.60002ac…", "eui.…"); None when it is derived from the
    # serial number (ONTAP).
    naa: str | None = None


@dataclass
class StorageInventory:
    pools: list[PoolInfo] = field(default_factory=list)
    svms: list[SvmInfo] = field(default_factory=list)
    volumes: list[VolumeInfo] = field(default_factory=list)
    luns: list[LunInfo] = field(default_factory=list)


@dataclass(frozen=True)
class Operation:
    """One provisioning request, as stored in the job parameters."""

    kind: str  # create-volume | resize-volume | delete-volume
    svm: str
    name: str  # volume name
    pool: str | None = None
    size_bytes: int | None = None  # create: volume size; resize: the new size
    protocol: str = "nfs"  # nfs | iscsi | none
    nfs_clients: tuple[str, ...] = ()
    initiators: tuple[str, ...] = ()
    os_type: str = "linux"
    lun_size_bytes: int | None = None

    @classmethod
    def from_params(cls, p: dict) -> Operation:
        return cls(
            kind=p["operation"],
            svm=p["svm"],
            name=p["name"],
            pool=p.get("pool"),
            size_bytes=p.get("size_bytes"),
            protocol=p.get("protocol") or "none",
            nfs_clients=tuple(p.get("nfs_clients") or ()),
            initiators=tuple(p.get("initiators") or ()),
            os_type=p.get("os_type") or "linux",
            lun_size_bytes=p.get("lun_size_bytes"),
        )


@dataclass
class Hooks:
    """The job runner follows the operation through these."""

    step: Callable[[str], Awaitable[None]]
    log: Callable[[str], Awaitable[None]]
    check_cancel: Callable[[], Awaitable[None]]


def gib(size: int | None) -> str:
    if size is None:
        return "?"
    value = size / GIB
    if value >= 1024:
        return f"{value / 1024:,.1f} TiB"
    return f"{value:,.0f} GiB" if value >= 10 else f"{value:,.1f} GiB"
