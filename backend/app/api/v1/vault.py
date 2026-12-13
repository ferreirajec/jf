from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import CurrentUser

router = APIRouter(prefix="/vault", tags=["vault"])


class VaultStatusOut(BaseModel):
    configured: bool
    address: str | None
    auth_method: str
    namespace: str | None
    kv_mount: str
    kv_version: int
    reachable: bool
    sealed: bool | None
    version: str | None
    authenticated: bool
    error: str | None


@router.get("/status", response_model=VaultStatusOut)
async def vault_status(_: CurrentUser) -> dict:
    """Is Vault configured, reachable, unsealed, and does DCM's login work? No secrets."""
    from app.vault.client import status

    return await status()
