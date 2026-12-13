"""Credentials whose secrets live in Vault: read them when the credential is used."""

from __future__ import annotations

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.credential import KIND_SECRETS, Credential
from app.vault.client import VaultError, read


def _message(exc: ValidationError) -> str:
    return "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())


async def secrets_from_vault(credential: Credential, use_cache: bool = True) -> dict[str, str]:
    """The secrets of ``credential`` in Vault, checked with the rules of a stored one.
    Keys: the secret names of its kind (community, password, private_key, ...) and,
    optionally, username."""
    from app.schemas.credential import CredentialCreate

    assert credential.vault_path
    data = await read(credential.vault_path, credential.vault_mount, use_cache=use_cache)
    secrets = {k: v for k, v in data.items() if k in KIND_SECRETS[credential.kind] and v}
    username = data.get("username") or credential.username
    where = f"{credential.vault_mount or 'default mount'}:{credential.vault_path}"
    try:
        CredentialCreate(
            name=credential.name,
            kind=credential.kind,
            username=username,
            auth_protocol=credential.auth_protocol,  # type: ignore[arg-type]
            priv_protocol=credential.priv_protocol,  # type: ignore[arg-type]
            **secrets,
        )
    except ValidationError as exc:
        raise VaultError(f"Vault secret {where}: {_message(exc)}") from None
    if data.get("username"):
        secrets["username"] = data["username"]
    return secrets


async def resolve(credential: Credential) -> Credential:
    """Make ``credential.secrets`` usable. No-op for a credential stored in the database."""
    if credential.in_vault:
        credential.__dict__["_vault_secrets"] = await secrets_from_vault(credential)
    return credential


async def load(db: AsyncSession, credential_id: int | None) -> Credential | None:
    """The credential, ready to log in with (raises VaultError)."""
    if credential_id is None:
        return None
    credential = await db.get(Credential, credential_id)
    if credential is not None:
        await resolve(credential)
    return credential


async def unusable(device: object | None, credential: Credential | None, kind: str) -> str | None:
    """Why a job cannot log in to ``device`` (None: it can; the Vault secret is read)."""
    if device is None:
        return "the device was deleted"
    if credential is None:
        return f"no {kind} credential"
    try:
        await resolve(credential)
    except VaultError as exc:
        return f"Vault: {exc}"
    return None
