import enum
from datetime import datetime

from sqlalchemy import DateTime, Enum, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.crypto import decrypt_json, encrypt_json
from app.db.session import Base


class CredentialKind(enum.StrEnum):
    SNMP_V2C = "snmp-v2c"
    SNMP_V3 = "snmp-v3"
    SSH = "ssh"
    API = "api"  # HTTPS REST API (storage arrays)

    @property
    def is_snmp(self) -> bool:
        return self in (CredentialKind.SNMP_V2C, CredentialKind.SNMP_V3)


class Credential(Base):
    """Reusable access credential. Non-secret fields are stored in clear so they can be
    shown; community strings, passwords and SSH keys are encrypted in ``secret``."""

    __tablename__ = "credentials"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    kind: Mapped[CredentialKind] = mapped_column(
        Enum(CredentialKind, values_callable=lambda e: [m.value for m in e], native_enum=False)
    )
    description: Mapped[str | None] = mapped_column(String(255))
    # SNMPv3 (USM) user, SSH or API login; unused for v2c.
    username: Mapped[str | None] = mapped_column(String(64))
    auth_protocol: Mapped[str | None] = mapped_column(String(16))
    priv_protocol: Mapped[str | None] = mapped_column(String(16))
    context_name: Mapped[str | None] = mapped_column(String(64))
    secret: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def secrets(self) -> dict:
        return decrypt_json(self.secret)

    @secrets.setter
    def secrets(self, value: dict) -> None:
        self.secret = encrypt_json(value)
