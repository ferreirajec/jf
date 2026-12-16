import enum
from datetime import datetime

from sqlalchemy import ColumnElement, DateTime, Enum, ForeignKey, String, Text, func, or_
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


def _enum(cls: type[enum.Enum]) -> Enum:
    return Enum(cls, values_callable=lambda e: [m.value for m in e], native_enum=False)


class DeviceType(enum.StrEnum):
    SWITCH = "switch"
    ROUTER = "router"
    FIREWALL = "firewall"
    SAN_SWITCH = "san-switch"
    STORAGE = "storage"
    SERVER = "server"
    HYPERVISOR = "hypervisor"  # virtualisation manager: vCenter, Hyper-V, HPE VME
    OTHER = "other"


class DeviceStatus(enum.StrEnum):
    UNKNOWN = "unknown"
    ONLINE = "online"
    UNREACHABLE = "unreachable"
    MAINTENANCE = "maintenance"


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    hostname: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    management_ip: Mapped[str] = mapped_column(String(45))
    vendor: Mapped[str] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    device_type: Mapped[DeviceType] = mapped_column(_enum(DeviceType))
    status: Mapped[DeviceStatus] = mapped_column(_enum(DeviceStatus), default=DeviceStatus.UNKNOWN)
    firmware_version: Mapped[str | None] = mapped_column(String(64))
    serial_number: Mapped[str | None] = mapped_column(String(128))
    site: Mapped[str | None] = mapped_column(String(128))
    rack: Mapped[str | None] = mapped_column(String(64))

    # Discovery
    credential_id: Mapped[int | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="RESTRICT"), index=True
    )
    snmp_port: Mapped[int] = mapped_column(default=161, server_default="161")
    sys_name: Mapped[str | None] = mapped_column(String(255))
    sys_description: Mapped[str | None] = mapped_column(Text)
    sys_object_id: Mapped[str | None] = mapped_column(String(128))
    sys_location: Mapped[str | None] = mapped_column(String(255))
    uptime_seconds: Mapped[int | None]
    discovery_plugin: Mapped[str | None] = mapped_column(String(64))
    last_discovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_discovery_error: Mapped[str | None] = mapped_column(Text)

    # SSH collection (optional, alongside or instead of SNMP)
    ssh_credential_id: Mapped[int | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="RESTRICT"), index=True
    )
    ssh_port: Mapped[int] = mapped_column(default=22, server_default="22")
    # Netmiko device type (cisco_ios, cisco_nxos, arista_eos); None = autodetect.
    ssh_platform: Mapped[str | None] = mapped_column(String(32))
    # Host key the device presented ("ssh-ed25519 AAAA..."): remembered at the first login
    # (SSH_HOST_KEY_POLICY=tofu) and required to match from then on.
    ssh_host_key: Mapped[str | None] = mapped_column(Text)
    ssh_host_key_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Old devices that only know SHA-1 key exchange, ssh-rsa host keys, 3DES or MD5.
    ssh_legacy_algorithms: Mapped[bool] = mapped_column(default=False, server_default="0")

    # Management REST API (storage arrays), alongside or instead of SNMP and SSH
    api_credential_id: Mapped[int | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="RESTRICT"), index=True
    )
    api_port: Mapped[int] = mapped_column(default=443, server_default="443")
    api_platform: Mapped[str | None] = mapped_column(String(32))  # netapp_ontap, vmware_vcenter…
    api_verify_tls: Mapped[bool] = mapped_column(default=True, server_default="1")

    # Health: worst status of the last readings (ok, warning, critical, unknown).
    health_status: Mapped[str] = mapped_column(
        String(16), default="unknown", server_default="unknown", index=True
    )
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


CREDENTIAL_COLUMNS = ("credential_id", "ssh_credential_id", "api_credential_id")


def has_credentials() -> ColumnElement[bool]:
    """Devices discovery can reach: with an SNMP, SSH or API credential."""
    return or_(*(getattr(Device, c).is_not(None) for c in CREDENTIAL_COLUMNS))
