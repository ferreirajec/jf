"""What a storage array reports through its API, replaced at every discovery."""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class _DeviceOwned:
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    uuid: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str | None] = mapped_column(String(32))
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class StoragePool(_DeviceOwned, Base):
    """Where capacity comes from: an ONTAP aggregate, a pool on other arrays."""

    __tablename__ = "storage_pools"

    node: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    available_bytes: Mapped[int | None] = mapped_column(BigInteger)


class StorageSvm(_DeviceOwned, Base):
    """A storage virtual machine (ONTAP SVM / vserver): the tenant volumes belong to."""

    __tablename__ = "storage_svms"

    protocols: Mapped[list[str]] = mapped_column(JSON, default=list)  # nfs, cifs, iscsi, fcp
    # Its data interfaces (LIFs): [{name, kind: ip|fc, address, wwpn, protocols, node, port}]
    interfaces: Mapped[list[dict]] = mapped_column(JSON, default=list)


class StorageVolume(_DeviceOwned, Base):
    __tablename__ = "storage_volumes"

    svm: Mapped[str | None] = mapped_column(String(255))
    pool: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    available_bytes: Mapped[int | None] = mapped_column(BigInteger)
    nas_path: Mapped[str | None] = mapped_column(String(255))  # junction path (NFS/SMB)
    export_policy: Mapped[str | None] = mapped_column(String(255))
    is_svm_root: Mapped[bool] = mapped_column(default=False)


class StorageLun(_DeviceOwned, Base):
    __tablename__ = "storage_luns"

    svm: Mapped[str | None] = mapped_column(String(255))
    volume: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    os_type: Mapped[str | None] = mapped_column(String(32))
    serial_number: Mapped[str | None] = mapped_column(String(64))
    igroups: Mapped[list[str]] = mapped_column(JSON, default=list)
    naa: Mapped[str | None] = mapped_column(String(64), index=True)


class StorageReadiness(Base):
    """The result of one run of the update-readiness checks of an array (kept for a while:
    the latest says whether the array is ready, the others show how it changed)."""

    __tablename__ = "storage_readiness"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    trigger: Mapped[str] = mapped_column(String(16))  # manual | scheduled
    ready: Mapped[bool] = mapped_column(Boolean, default=False)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str] = mapped_column(String(255))
    # [{area, status, detail}]; empty when the array could not be read
    checks: Mapped[list[dict]] = mapped_column(JSON, default=list)
    failure: Mapped[str | None] = mapped_column(Text)  # why the array could not be read


class StorageReadinessLock(Base):
    """An array whose update-readiness checks are running: one run at a time per array, on
    request or scheduled, across the API and every worker. A lock older than a few minutes
    is left by a run that died, and is taken over."""

    __tablename__ = "storage_readiness_locks"

    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
