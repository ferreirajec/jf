"""Compute discovery through a virtualisation manager, and the stored inventory."""

from __future__ import annotations

import dataclasses

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.compute import hci
from app.compute.base import ComputeInventory
from app.compute.drivers import DRIVERS, driver_for
from app.models import (
    ComputeCluster,
    ComputeDatastore,
    ComputeHost,
    ComputeNetwork,
    ComputeVm,
    Credential,
    Device,
    HciCluster,
    HciDatastore,
    HciHost,
)
from app.plugins.base import DiscoveryResult

TABLES = (
    (ComputeCluster, "clusters"),
    (ComputeHost, "hosts"),
    (ComputeVm, "vms"),
    (ComputeDatastore, "datastores"),
    (ComputeNetwork, "networks"),
)


def is_compute(platform: str | None) -> bool:
    return platform in DRIVERS


async def discover_compute(device: Device, credential: Credential) -> tuple[str, DiscoveryResult]:
    """Returns (plugin name, result)."""
    secrets = credential.secrets
    async with driver_for(
        device.api_platform or "",
        device.management_ip,
        device.api_port,
        secrets.get("username") or credential.username or "",
        secrets.get("password", ""),
        device.api_verify_tls,
    ) as driver:
        return f"api_{driver.platform}", await driver.collect()


async def store_compute(db: AsyncSession, device: Device, inventory: ComputeInventory) -> None:
    for model, attr in TABLES:
        await db.execute(delete(model).where(model.device_id == device.id))
        for item in getattr(inventory, attr):
            db.add(model(device_id=device.id, **dataclasses.asdict(item)))


HCI_TABLES = (
    (HciCluster, "clusters"),
    (HciHost, "hosts"),
    (HciDatastore, "datastores"),
)


async def store_hci(db: AsyncSession, device: Device, inventory: hci.HciInventory) -> None:
    for model, attr in HCI_TABLES:
        await db.execute(delete(model).where(model.device_id == device.id))
        for item in getattr(inventory, attr):
            db.add(model(device_id=device.id, **dataclasses.asdict(item)))
