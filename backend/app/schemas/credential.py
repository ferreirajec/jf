from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from app.models.credential import CredentialKind

AuthProtocol = Literal["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"]
PrivProtocol = Literal["DES", "3DES", "AES", "AES192", "AES256"]


SECRET_NAMES = (
    "community",
    "auth_password",
    "priv_password",
    "password",
    "private_key",
    "passphrase",
    "enable_secret",
)


class CredentialFields(BaseModel):
    description: str | None = Field(default=None, max_length=255)
    community: str | None = Field(default=None, min_length=1, max_length=128)
    username: str | None = Field(default=None, min_length=1, max_length=64)
    auth_protocol: AuthProtocol | None = None
    auth_password: str | None = Field(default=None, min_length=8, max_length=128)
    priv_protocol: PrivProtocol | None = None
    priv_password: str | None = Field(default=None, min_length=8, max_length=128)
    context_name: str | None = Field(default=None, max_length=64)
    # SSH
    password: str | None = Field(default=None, min_length=1, max_length=256)
    private_key: str | None = Field(default=None, min_length=1, max_length=16_384)
    passphrase: str | None = Field(default=None, min_length=1, max_length=256)
    enable_secret: str | None = Field(default=None, min_length=1, max_length=256)
    # Secrets in HashiCorp Vault instead of the database: path in the KV engine, and the
    # mount when it is not VAULT_KV_MOUNT.
    vault_path: str | None = Field(default=None, min_length=1, max_length=255)
    vault_mount: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("vault_path", "vault_mount")
    @classmethod
    def _vault_path(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        from app.vault.client import check_path

        return check_path(value, "mount" if info.field_name == "vault_mount" else "path")


class CredentialCreate(CredentialFields):
    name: str = Field(min_length=1, max_length=128)
    kind: CredentialKind

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.vault_path:
            given = [k for k in SECRET_NAMES if getattr(self, k)]
            if given:
                raise ValueError(
                    f"the secrets come from Vault: do not send {', '.join(sorted(given))}"
                )
            if (
                self.kind == CredentialKind.SNMP_V3
                and self.priv_protocol
                and not (self.auth_protocol)
            ):
                raise ValueError("SNMP v3 privacy (encryption) requires authentication")
            return self  # checked against the Vault secret when it is read
        if self.vault_mount:
            raise ValueError("vault_mount needs vault_path")
        if self.kind == CredentialKind.SNMP_V2C:
            if not self.community:
                raise ValueError("community is required for SNMP v2c")
            return self
        if self.kind == CredentialKind.API:
            if not self.username or not self.password:
                raise ValueError("username and password are required for an API credential")
            return self
        if self.kind == CredentialKind.SSH:
            if not self.username:
                raise ValueError("username is required for SSH")
            if not self.password and not self.private_key:
                raise ValueError("SSH needs a password or a private key")
            if self.private_key:
                from app.discovery.ssh import SshError, load_private_key

                try:
                    load_private_key(self.private_key, self.passphrase)
                except SshError as exc:
                    raise ValueError(str(exc)) from None
            return self
        if not self.username:
            raise ValueError("username is required for SNMP v3")
        if self.auth_protocol and not self.auth_password:
            raise ValueError("auth_password is required when auth_protocol is set")
        if self.priv_protocol and not self.auth_protocol:
            raise ValueError("SNMP v3 privacy (encryption) requires authentication")
        if self.priv_protocol and not self.priv_password:
            raise ValueError("priv_password is required when priv_protocol is set")
        return self


class CredentialUpdate(CredentialFields):
    """Omitted secret fields keep their stored value."""

    name: str | None = Field(default=None, min_length=1, max_length=128)


class CredentialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    kind: CredentialKind
    description: str | None
    username: str | None
    auth_protocol: str | None
    priv_protocol: str | None
    context_name: str | None
    # Names of the secrets stored (never their values), e.g. ["password", "private_key"];
    # empty for a credential in Vault (secret_source "vault").
    secret_fields: list[str] = []
    secret_source: Literal["database", "vault"] = "database"
    vault_mount: str | None = None
    vault_path: str | None = None
    created_at: datetime
    updated_at: datetime
    device_count: int = 0


class VaultCheckOut(BaseModel):
    ok: bool
    fields: list[str] = []  # names of the secrets found (never the values)
    error: str | None = None
