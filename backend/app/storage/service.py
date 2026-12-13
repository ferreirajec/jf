"""Storage discovery through the array API, and the stored inventory."""

from __future__ import annotations

import dataclasses

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Credential, Device, StorageLun, StoragePool, StorageSvm, StorageVolume
from app.plugins.base import DiscoveryResult
from app.storage.base import StorageInventory
from app.storage.drivers import driver_for

TABLES = (
    (StoragePool, "pools"),
    (StorageSvm, "svms"),
    (StorageVolume, "volumes"),
    (StorageLun, "luns"),
)


def driver_for_device(device: Device, credential: Credential, timeout: float = 30):
    secrets = credential.secrets
    return driver_for(
        device.api_platform,
        device.management_ip,
        device.api_port,
        secrets.get("username") or credential.username or "",
        secrets.get("password", ""),
        device.api_verify_tls,
        timeout,
    )


async def discover_api(device: Device, credential: Credential) -> tuple[str, DiscoveryResult]:
    """Returns (plugin name, result)."""
    async with driver_for_device(device, credential) as driver:
        return f"api_{driver.platform}", await driver.collect()


async def store_storage(db: AsyncSession, device: Device, inventory: StorageInventory) -> None:
    for model, attr in TABLES:
        await db.execute(delete(model).where(model.device_id == device.id))
        for item in getattr(inventory, attr):
            db.add(model(device_id=device.id, **dataclasses.asdict(item)))
