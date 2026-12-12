from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, DbSession, require_roles
from app.models import Credential, CredentialKind, Device
from app.models.user import Role
from app.schemas.credential import CredentialCreate, CredentialOut, CredentialUpdate

router = APIRouter(prefix="/credentials", tags=["credentials"])

can_manage = require_roles(Role.OPERATOR, Role.NETWORK_ENGINEER, Role.STORAGE_ENGINEER)

SECRET_FIELDS = (
    "community",
    "auth_password",
    "priv_password",
    "password",
    "private_key",
    "passphrase",
    "enable_secret",
)
# Secrets each kind may hold; anything else is dropped.
KIND_SECRETS = {
    CredentialKind.SNMP_V2C: {"community"},
    CredentialKind.SNMP_V3: {"auth_password", "priv_password"},
    CredentialKind.SSH: {"password", "private_key", "passphrase", "enable_secret"},
    CredentialKind.API: {"password"},
}
USING_COLUMNS = (Device.credential_id, Device.ssh_credential_id, Device.api_credential_id)


def _using(credential_id: int):
    return or_(*(column == credential_id for column in USING_COLUMNS))


def _to_out(credential: Credential, count: int) -> CredentialOut:
    return CredentialOut.model_validate(credential).model_copy(
        update={"device_count": count, "secret_fields": sorted(credential.secrets)}
    )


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
    secrets = credential.secrets
    for key in KIND_SECRETS[credential.kind]:
        if data.get(key):
            secrets[key] = data[key]
    # An explicit null removes an optional SSH secret (e.g. the enable secret).
    for key in ("password", "private_key", "passphrase", "enable_secret"):
        if key in data and data[key] is None:
            secrets.pop(key, None)
    for key in (
        "name",
        "description",
        "username",
        "auth_protocol",
        "priv_protocol",
        "context_name",
    ):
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
