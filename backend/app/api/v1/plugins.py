from fastapi import APIRouter

from app.api.deps import CurrentUser
from app.plugins import all_plugins
from app.plugins.base import SshDiscoveryPlugin
from app.schemas.discovery import PluginOut

router = APIRouter(prefix="/plugins", tags=["plugins"])


@router.get("", response_model=list[PluginOut])
async def list_plugins(_: CurrentUser) -> list[PluginOut]:
    return [
        PluginOut(
            name=p.metadata.name,
            protocol="ssh" if isinstance(p, SshDiscoveryPlugin) else "snmp",
            version=p.metadata.version,
            vendor=p.metadata.vendor,
            category=p.metadata.category,
            capabilities=list(p.metadata.capabilities),
            description=p.metadata.description,
            enterprise_ids=list(p.enterprise_ids),
            platforms=list(getattr(p, "platforms", ())),
        )
        for p in all_plugins()
    ]
