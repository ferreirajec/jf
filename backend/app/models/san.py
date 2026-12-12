"""What a Fibre Channel switch reports over its CLI, replaced at every discovery."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class _SanOwned:
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SanSwitch(_SanOwned, Base):
    """The switch's place in its fabrics (one row per switch)."""

    __tablename__ = "san_switches"

    switch_wwn: Mapped[str | None] = mapped_column(String(32), index=True)
    domain_id: Mapped[int | None] = mapped_column(Integer)
    zoneset: Mapped[str | None] = mapped_column(String(255))
    # [{vsan, fabric_wwn, fabric_name, principal, domain_id, switch_wwn}]
    fabrics: Mapped[list[dict]] = mapped_column(JSON, default=list)


class SanPort(_SanOwned, Base):
    __tablename__ = "san_ports"

    name: Mapped[str] = mapped_column(String(64))
    index: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str | None] = mapped_column(String(64))
    online: Mapped[bool] = mapped_column(Boolean, default=False)
    port_type: Mapped[str | None] = mapped_column(String(8))
    speed: Mapped[str | None] = mapped_column(String(16))
    wwpn: Mapped[str | None] = mapped_column(String(32))
    vsan: Mapped[int | None] = mapped_column(Integer)
    neighbor: Mapped[str | None] = mapped_column(String(255))
    port_channel: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(String(255))
    crc_errors: Mapped[int | None] = mapped_column(Integer)
    link_failures: Mapped[int | None] = mapped_column(Integer)
    sync_losses: Mapped[int | None] = mapped_column(Integer)
    signal_losses: Mapped[int | None] = mapped_column(Integer)


class SanLogin(_SanOwned, Base):
    """A host or storage port logged in to the switch (FLOGI / local name server)."""

    __tablename__ = "san_logins"

    port: Mapped[str | None] = mapped_column(String(64))
    wwpn: Mapped[str] = mapped_column(String(32), index=True)
    wwnn: Mapped[str | None] = mapped_column(String(32))
    fcid: Mapped[str | None] = mapped_column(String(16))
    vsan: Mapped[int | None] = mapped_column(Integer)
    fabric: Mapped[str | None] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(24), default="unknown")
    alias: Mapped[str | None] = mapped_column(String(255))
    symbolic: Mapped[str | None] = mapped_column(String(255))
    vendor: Mapped[str | None] = mapped_column(String(64))


class SanZone(_SanOwned, Base):
    """A zone of the active (effective) zoning configuration."""

    __tablename__ = "san_zones"

    zoneset: Mapped[str | None] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255))
    vsan: Mapped[int | None] = mapped_column(Integer)
    members: Mapped[list[str]] = mapped_column(JSON, default=list)
