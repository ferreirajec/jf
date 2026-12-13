"""What an HPE SimpliVity federation reports (through any of its OmniStack Virtual
Controllers): OmniStack clusters, nodes and datastores. Replaced at every discovery of the
federation's device; the checks are computed from these rows (app.compute.hci)."""

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class _HciOwned:
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    ref: Mapped[str | None] = mapped_column(String(128))  # SimpliVity's id
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class HciCluster(_HciOwned, Base):
    __tablename__ = "hci_clusters"

    datacenter: Mapped[str | None] = mapped_column(String(255))
    version: Mapped[str | None] = mapped_column(String(64))
    hypervisor_type: Mapped[str | None] = mapped_column(String(32))
    members: Mapped[list[str]] = mapped_column(JSON, default=list)
    arbiter_address: Mapped[str | None] = mapped_column(String(255))
    arbiter_configured: Mapped[bool | None] = mapped_column(Boolean)
    arbiter_required: Mapped[bool | None] = mapped_column(Boolean)
    arbiter_connected: Mapped[bool | None] = mapped_column(Boolean)
    upgrade_state: Mapped[str | None] = mapped_column(String(32))
    allocated_bytes: Mapped[int | None] = mapped_column(BigInteger)
    used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    free_bytes: Mapped[int | None] = mapped_column(BigInteger)
    stored_vm_data_bytes: Mapped[int | None] = mapped_column(BigInteger)
    capacity_savings_bytes: Mapped[int | None] = mapped_column(BigInteger)
    efficiency_ratio: Mapped[str | None] = mapped_column(String(32))
    deduplication_ratio: Mapped[str | None] = mapped_column(String(32))
    compression_ratio: Mapped[str | None] = mapped_column(String(32))
    time_zone: Mapped[str | None] = mapped_column(String(64))


class HciHost(_HciOwned, Base):
    __tablename__ = "hci_hosts"

    cluster: Mapped[str | None] = mapped_column(String(255))
    model: Mapped[str | None] = mapped_column(String(128))
    version: Mapped[str | None] = mapped_column(String(64))
    state: Mapped[str | None] = mapped_column(String(32))
    upgrade_state: Mapped[str | None] = mapped_column(String(32))
    can_rollback: Mapped[bool | None] = mapped_column(Boolean)
    current_feature_level: Mapped[int | None] = mapped_column(Integer)
    potential_feature_level: Mapped[int | None] = mapped_column(Integer)
    management_ip: Mapped[str | None] = mapped_column(String(45))
    storage_ip: Mapped[str | None] = mapped_column(String(45))
    federation_ip: Mapped[str | None] = mapped_column(String(45))
    virtual_controller_name: Mapped[str | None] = mapped_column(String(255))
    hypervisor_management_system: Mapped[str | None] = mapped_column(String(255))
    hypervisor_management_system_name: Mapped[str | None] = mapped_column(String(255))
    compute_cluster_name: Mapped[str | None] = mapped_column(String(255))
    allocated_bytes: Mapped[int | None] = mapped_column(BigInteger)
    used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    free_bytes: Mapped[int | None] = mapped_column(BigInteger)
    serial_number: Mapped[str | None] = mapped_column(String(128), index=True)
    manufacturer: Mapped[str | None] = mapped_column(String(128))
    firmware_revision: Mapped[str | None] = mapped_column(String(64))
    hardware_status: Mapped[str | None] = mapped_column(String(32))
    raid_status: Mapped[str | None] = mapped_column(String(32))
    battery_status: Mapped[str | None] = mapped_column(String(32))
    disks: Mapped[list[dict]] = mapped_column(JSON, default=list)
    hardware_error: Mapped[str | None] = mapped_column(String(500))


class HciDatastore(_HciOwned, Base):
    __tablename__ = "hci_datastores"

    cluster: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    policy: Mapped[str | None] = mapped_column(String(255))
    single_replica: Mapped[bool | None] = mapped_column(Boolean)
    mount_directory: Mapped[str | None] = mapped_column(String(500))
