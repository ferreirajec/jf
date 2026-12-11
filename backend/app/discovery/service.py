"""Run one discovery: talk SNMP to the device, update inventory and neighbours."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime

import structlog
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.discovery.snmp import SnmpAuth, SnmpClient, SnmpError, SnmpV2c, SnmpV3
from app.models import (
    Credential,
    CredentialKind,
    Device,
    DeviceNeighbor,
    DeviceStatus,
    DeviceType,
    DiscoveryRun,
    FirmwareChange,
    InventoryItem,
    RunStatus,
)
from app.plugins import select_snmp_plugin
from app.plugins.base import DiscoveryResult
from app.plugins.snmp_generic import SYS_DESCR, SYS_OBJECT_ID, text

logger = structlog.get_logger("dcm.discovery")


def snmp_auth(credential: Credential) -> SnmpAuth:
    secrets = credential.secrets
    if credential.kind == CredentialKind.SNMP_V2C:
        return SnmpV2c(community=secrets["community"])
    return SnmpV3(
        username=credential.snmp_username or "",
        auth_protocol=credential.auth_protocol,  # type: ignore[arg-type]
        auth_password=secrets.get("auth_password"),
        priv_protocol=credential.priv_protocol,  # type: ignore[arg-type]
        priv_password=secrets.get("priv_password"),
        context_name=credential.context_name or "",
    )


async def discover_with(host: str, port: int, auth: SnmpAuth) -> tuple[str, DiscoveryResult]:
    """Pick the plugin from sysObjectID and run it. Returns (plugin name, result)."""
    settings = get_settings()
    client = SnmpClient(
        host,
        auth,
        port=port,
        timeout=settings.snmp_timeout_seconds,
        retries=settings.snmp_retries,
    )
    try:
        ident = await client.get(SYS_OBJECT_ID, SYS_DESCR)
        plugin = select_snmp_plugin(text(ident.get(SYS_OBJECT_ID)), text(ident.get(SYS_DESCR)))
        return plugin.metadata.name, await plugin.discover(client)
    finally:
        client.close()


def _name_candidates(name: str | None) -> list[str]:
    if not name:
        return []
    name = name.lower()
    return list({name, name.split(".")[0]})


async def _match_device(
    db: AsyncSession, own_id: int, name: str | None, ip: str | None
) -> int | None:
    names = _name_candidates(name)
    conditions = []
    if names:
        conditions += [
            func.lower(Device.hostname).in_(names),
            func.lower(Device.sys_name).in_(names),
        ]
    if ip:
        conditions.append(Device.management_ip == ip)
    if not conditions:
        return None
    return await db.scalar(
        select(Device.id).where(Device.id != own_id, or_(*conditions)).order_by(Device.id).limit(1)
    )


def _apply(device: Device, result: DiscoveryResult, plugin: str) -> None:
    device.sys_name = result.sys_name
    device.sys_description = result.sys_description
    device.sys_object_id = result.sys_object_id
    device.sys_location = result.sys_location
    device.uptime_seconds = result.uptime_seconds
    device.discovery_plugin = plugin
    # Only overwrite inventory fields with values the device actually reported.
    for field in ("vendor", "model", "serial_number", "firmware_version"):
        value = getattr(result, field)
        if value:
            setattr(device, field, value)
    if result.device_type and device.device_type == DeviceType.OTHER:
        device.device_type = DeviceType(result.device_type)
    device.status = DeviceStatus.ONLINE
    device.last_discovered_at = datetime.now(UTC)
    device.last_discovery_error = None


async def run_discovery(db: AsyncSession, run_id: int) -> DiscoveryRun:
    run = await db.get(DiscoveryRun, run_id)
    if run is None:
        raise LookupError(f"discovery run {run_id} not found")
    device = await db.get(Device, run.device_id)
    assert device is not None  # FK with ON DELETE CASCADE
    log = logger.bind(run_id=run.id, device_id=device.id, hostname=device.hostname)

    run.status = RunStatus.RUNNING
    run.started_at = datetime.now(UTC)
    await db.commit()

    try:
        if device.credential_id is None:
            raise SnmpError("device has no credential")
        credential = await db.get(Credential, device.credential_id)
        assert credential is not None
        plugin, result = await asyncio.wait_for(
            discover_with(device.management_ip, device.snmp_port, snmp_auth(credential)),
            timeout=120,
        )
    except (SnmpError, TimeoutError) as exc:
        message = str(exc) or "discovery timed out"
        log.warning("discovery failed", error=message)
        device.status = DeviceStatus.UNREACHABLE
        device.last_discovery_error = message
        run.status, run.error = RunStatus.FAILED, message
    except Exception as exc:  # unexpected: record it and keep the worker alive
        log.exception("discovery crashed")
        device.last_discovery_error = f"internal error: {exc}"
        run.status, run.error = RunStatus.FAILED, f"internal error: {exc}"
    else:
        previous_firmware = device.firmware_version
        had_firmware_history = await db.scalar(
            select(FirmwareChange.id).where(FirmwareChange.device_id == device.id).limit(1)
        )
        _apply(device, result, plugin)
        if result.firmware_version and (
            result.firmware_version != previous_firmware or not had_firmware_history
        ):
            db.add(
                FirmwareChange(
                    device_id=device.id,
                    # A version typed in by hand before the first discovery is not history.
                    previous_version=previous_firmware if had_firmware_history else None,
                    new_version=result.firmware_version,
                    discovery_run_id=run.id,
                )
            )
        await db.execute(delete(InventoryItem).where(InventoryItem.device_id == device.id))
        for item in result.inventory:
            db.add(InventoryItem(device_id=device.id, **dataclasses.asdict(item)))
        await db.execute(delete(DeviceNeighbor).where(DeviceNeighbor.device_id == device.id))
        for n in result.neighbors:
            db.add(
                DeviceNeighbor(
                    device_id=device.id,
                    local_port=n.local_port,
                    remote_system_name=n.remote_system_name,
                    remote_port=n.remote_port,
                    remote_port_description=n.remote_port_description,
                    remote_chassis_id=n.remote_chassis_id,
                    remote_management_ip=n.remote_management_ip,
                    remote_system_description=n.remote_system_description,
                    remote_device_id=await _match_device(
                        db, device.id, n.remote_system_name, n.remote_management_ip
                    ),
                )
            )
        run.status, run.plugin = RunStatus.SUCCESS, plugin
        log.info(
            "discovery succeeded",
            plugin=plugin,
            neighbors=len(result.neighbors),
            inventory=len(result.inventory),
        )

    run.finished_at = datetime.now(UTC)
    await db.commit()
    return run
