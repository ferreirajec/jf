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


# Secrets each kind may hold; anything else is dropped.
KIND_SECRETS = {
    CredentialKind.SNMP_V2C: {"community"},
    CredentialKind.SNMP_V3: {"auth_password", "priv_password"},
    CredentialKind.SSH: {"password", "private_key", "passphrase", "enable_secret"},
    CredentialKind.API: {"password"},
}


class Credential(Base):
    """Reusable access credential. Non-secret fields are stored in clear so they can be
    shown; community strings, passwords and SSH keys are encrypted in ``secret``, or kept in
    HashiCorp Vault when ``vault_path`` is set (then read when the credential is used, see
    ``app.vault.credentials``)."""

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
    # Secrets in Vault: path of the secret in the KV engine (mount: VAULT_KV_MOUNT unless set).
    vault_mount: Mapped[str | None] = mapped_column(String(128))
    vault_path: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def in_vault(self) -> bool:
        return bool(self.vault_path)

    @property
    def secrets(self) -> dict:
        """The secrets to log in with. For a Vault credential, only after
        ``app.vault.credentials.resolve`` read them (it also gives "username" when the
        Vault secret has one)."""
        if self.in_vault:
            resolved = self.__dict__.get("_vault_secrets")
            if resolved is None:
                raise RuntimeError(f"credential {self.name!r}: Vault secret not read yet")
            return dict(resolved)
        return decrypt_json(self.secret)

    @secrets.setter
    def secrets(self, value: dict) -> None:
        self.secret = encrypt_json(value)
