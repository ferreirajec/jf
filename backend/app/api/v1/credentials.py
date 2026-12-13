from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, DbSession, require_roles
from app.core.crypto import decrypt_json
from app.models import Credential, CredentialKind, Device
from app.models.credential import KIND_SECRETS
from app.models.user import Role
from app.schemas.credential import (
    SECRET_NAMES,
    CredentialCreate,
    CredentialOut,
    CredentialUpdate,
    VaultCheckOut,
)
from app.vault.client import VaultError, configured
from app.vault.credentials import secrets_from_vault

router = APIRouter(prefix="/credentials", tags=["credentials"])

can_manage = require_roles(Role.OPERATOR, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER)

PLAIN_FIELDS = ("name", "description", "username", "auth_protocol", "priv_protocol", "context_name")
USING_COLUMNS = (Device.credential_id, Device.ssh_credential_id, Device.api_credential_id)


def _using(credential_id: int):
    return or_(*(column == credential_id for column in USING_COLUMNS))


def _to_out(credential: Credential, count: int) -> CredentialOut:
    in_vault = credential.in_vault
    return CredentialOut.model_validate(credential).model_copy(
        update={
            "device_count": count,
            "secret_fields": [] if in_vault else sorted(credential.secrets),
            "secret_source": "vault" if in_vault else "database",
        }
    )


async def _check_vault(credential: Credential) -> None:
    """A credential in Vault is saved only if its secret can be read and is complete."""
    if not configured():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Vault is not configured (VAULT_ADDR)"
        )
    try:
        await secrets_from_vault(credential, use_cache=False)
    except VaultError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Vault: {exc}") from None


async def _out(db: DbSession, credential: Credential) -> CredentialOut:
    count = await db.scalar(select(func.count()).select_from(Device).where(_using(credential.id)))
    return _to_out(credential, count or 0)


async def _get_or_404(db: DbSession, credential_id: int) -> Credential:
    credential = await db.get(Credential, credential_id)
    if credential is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Credential not found")
    return credential


async def _commit(db: DbSession) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Credential name already exists") from None


@router.get("", response_model=list[CredentialOut])
async def list_credentials(db: DbSession, _: CurrentUser) -> list[CredentialOut]:
    counts: dict[int, int] = {}
    for column in USING_COLUMNS:
        rows = await db.execute(
            select(column, func.count()).where(column.is_not(None)).group_by(column)
        )
        for credential_id, count in rows.all():
            counts[credential_id] = counts.get(credential_id, 0) + count
    credentials = await db.scalars(select(Credential).order_by(Credential.name))
    return [_to_out(c, counts.get(c.id, 0)) for c in credentials]


@router.post(
    "", response_model=CredentialOut, status_code=status.HTTP_201_CREATED, dependencies=[can_manage]
)
async def create_credential(db: DbSession, body: CredentialCreate) -> CredentialOut:
    v3 = body.kind == CredentialKind.SNMP_V3
    credential = Credential(
        name=body.name,
        kind=body.kind,
        description=body.description,
        username=body.username if body.kind != CredentialKind.SNMP_V2C else None,
        auth_protocol=body.auth_protocol if v3 else None,
        priv_protocol=body.priv_protocol if v3 else None,
        context_name=body.context_name if v3 else None,
    )
    credential.secrets = {k: getattr(body, k) for k in KIND_SECRETS[body.kind] if getattr(body, k)}
    if body.vault_path:
        credential.vault_path, credential.vault_mount = body.vault_path, body.vault_mount
        await _check_vault(credential)
    db.add(credential)
    await _commit(db)
    await db.refresh(credential)
    return await _out(db, credential)


@router.get("/{credential_id}", response_model=CredentialOut)
async def get_credential(db: DbSession, _: CurrentUser, credential_id: int) -> CredentialOut:
    return await _out(db, await _get_or_404(db, credential_id))


@router.patch("/{credential_id}", response_model=CredentialOut, dependencies=[can_manage])
async def update_credential(
    db: DbSession, credential_id: int, body: CredentialUpdate
) -> CredentialOut:
    credential = await _get_or_404(db, credential_id)
    data = body.model_dump(exclude_unset=True)
    if "vault_path" in data or "vault_mount" in data:
        credential.vault_path = data.get("vault_path", credential.vault_path)
        credential.vault_mount = data.get("vault_mount", credential.vault_mount)
        if not credential.vault_path:
            credential.vault_mount = None
    if credential.in_vault:
        return await _update_vault_credential(db, credential, data)
    # Back from Vault, or stored in the database all along.
    secrets = decrypt_json(credential.secret)
    for key in KIND_SECRETS[credential.kind]:
        if data.get(key):
            secrets[key] = data[key]
    # An explicit null removes an optional SSH secret (e.g. the enable secret).
    for key in ("password", "private_key", "passphrase", "enable_secret"):
        if key in data and data[key] is None:
            secrets.pop(key, None)
    for key in PLAIN_FIELDS:
        if key in data:
            setattr(credential, key, data[key])

    # Re-validate the merged result with the same rules as creation.
    try:
        CredentialCreate(
            name=credential.name,
            kind=credential.kind,
            username=credential.username,
            auth_protocol=credential.auth_protocol,  # type: ignore[arg-type]
            priv_protocol=credential.priv_protocol,  # type: ignore[arg-type]
            **secrets,
        )
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    if credential.kind == CredentialKind.SNMP_V3:
        if not credential.auth_protocol:
            secrets.pop("auth_password", None)
        if not credential.priv_protocol:
            secrets.pop("priv_password", None)
    credential.secrets = secrets
    await _commit(db)
    await db.refresh(credential)
    return await _out(db, credential)


async def _update_vault_credential(
    db: DbSession, credential: Credential, data: dict
) -> CredentialOut:
    given = [k for k in SECRET_NAMES if data.get(k)]
    if given:
        await db.rollback()
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"the secrets come from Vault: do not send {', '.join(sorted(given))}",
        )
    for key in PLAIN_FIELDS:
        if key in data:
            setattr(credential, key, data[key])
    credential.secrets = {}  # nothing of it stays in the database
    try:
        await _check_vault(credential)
    except HTTPException:
        await db.rollback()
        raise
    await _commit(db)
    await db.refresh(credential)
    return await _out(db, credential)


@router.post(
    "/{credential_id}/vault-check", response_model=VaultCheckOut, dependencies=[can_manage]
)
async def vault_check(db: DbSession, credential_id: int) -> VaultCheckOut:
    """Read the credential's secret from Vault now (no cache): is it there and complete?"""
    credential = await _get_or_404(db, credential_id)
    if not credential.in_vault:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The credential is not in Vault")
    try:
        secrets = await secrets_from_vault(credential, use_cache=False)
    except VaultError as exc:
        return VaultCheckOut(ok=False, error=str(exc))
    return VaultCheckOut(ok=True, fields=sorted(secrets))


@router.delete(
    "/{credential_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[can_manage]
)
async def delete_credential(db: DbSession, credential_id: int) -> Response:
    credential = await _get_or_404(db, credential_id)
    in_use = await db.scalar(select(func.count()).select_from(Device).where(_using(credential_id)))
    if in_use:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Credential is used by {in_use} device(s)")
    await db.delete(credential)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
