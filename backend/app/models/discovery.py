import enum
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text, false, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class RunStatus(enum.StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"


class DiscoveryRun(Base):
    __tablename__ = "discovery_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    status: Mapped[RunStatus] = mapped_column(
        Enum(RunStatus, values_callable=lambda e: [m.value for m in e], native_enum=False),
        default=RunStatus.PENDING,
    )
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual | scheduled
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    plugin: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeviceNeighbor(Base):
    """An LLDP or CDP neighbour seen on one of the device's ports at the last discovery."""

    __tablename__ = "device_neighbors"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    local_port: Mapped[str | None] = mapped_column(String(128))
    remote_system_name: Mapped[str | None] = mapped_column(String(255))
    remote_port: Mapped[str | None] = mapped_column(String(128))
    remote_port_description: Mapped[str | None] = mapped_column(String(255))
    remote_chassis_id: Mapped[str | None] = mapped_column(String(128))
    remote_management_ip: Mapped[str | None] = mapped_column(String(45))
    remote_system_description: Mapped[str | None] = mapped_column(Text)
    remote_platform: Mapped[str | None] = mapped_column(String(128))
    protocol: Mapped[str] = mapped_column(String(8), default="lldp", server_default="lldp")
    # Set when the neighbour is itself a device in the inventory.
    remote_device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), index=True
    )
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SwitchPort(Base):
    """Layer-2 configuration of an Ethernet switch port, read at the last discovery."""

    __tablename__ = "switch_ports"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    mode: Mapped[str | None] = mapped_column(String(16))  # access | trunk | routed | other
    access_vlan: Mapped[int | None] = mapped_column(Integer)
    native_vlan: Mapped[int | None] = mapped_column(Integer)
    allowed_vlans: Mapped[str | None] = mapped_column(Text)  # "10,20,100-110"
    voice_vlan: Mapped[int | None] = mapped_column(Integer)


class MacEntry(Base):
    """A MAC address the switch learned on one of its ports (its forwarding table)."""

    __tablename__ = "mac_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    mac: Mapped[str] = mapped_column(String(17), index=True)
    port: Mapped[str] = mapped_column(String(128))
    vlan: Mapped[int | None] = mapped_column(Integer)
    static: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
