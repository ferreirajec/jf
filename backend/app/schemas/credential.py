from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.credential import CredentialKind

AuthProtocol = Literal["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"]
PrivProtocol = Literal["DES", "3DES", "AES", "AES192", "AES256"]


class CredentialFields(BaseModel):
    description: str | None = Field(default=None, max_length=255)
    community: str | None = Field(default=None, min_length=1, max_length=128)
    snmp_username: str | None = Field(default=None, min_length=1, max_length=64)
    auth_protocol: AuthProtocol | None = None
    auth_password: str | None = Field(default=None, min_length=8, max_length=128)
    priv_protocol: PrivProtocol | None = None
    priv_password: str | None = Field(default=None, min_length=8, max_length=128)
    context_name: str | None = Field(default=None, max_length=64)


class CredentialCreate(CredentialFields):
    name: str = Field(min_length=1, max_length=128)
    kind: CredentialKind

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.kind == CredentialKind.SNMP_V2C:
            if not self.community:
                raise ValueError("community is required for SNMP v2c")
            return self
        if not self.snmp_username:
            raise ValueError("snmp_username is required for SNMP v3")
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
    snmp_username: str | None
    auth_protocol: str | None
    priv_protocol: str | None
    context_name: str | None
    created_at: datetime
    updated_at: datetime
    device_count: int = 0
