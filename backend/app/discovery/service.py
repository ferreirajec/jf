"""Run one discovery: talk SNMP and/or SSH to the device, then update its inventory,
firmware, neighbours and health."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime

import structlog
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.compute.base import ComputeError
from app.compute.service import discover_compute, is_compute, store_compute, store_hci
from app.core.config import get_settings
from app.discovery.hostkeys import HostKey
from app.discovery.snmp import SnmpAuth, SnmpClient, SnmpError, SnmpV2c, SnmpV3
from app.discovery.ssh import SshAuth, SshError, discover_ssh
from app.models import (
    Credential,
    CredentialKind,
    Device,
    DeviceNeighbor,
    DeviceStatus,
    DeviceType,
    DiscoveryRun,
    FirmwareChange,
    HealthSensor,
    InventoryItem,
    MacEntry,
    RunStatus,
    SwitchPort,
)
from app.models.device import CREDENTIAL_COLUMNS
from app.plugins import select_snmp_plugin
from app.plugins.base import DiscoveryResult
from app.plugins.health import overall_status
from app.plugins.snmp_generic import SYS_DESCR, SYS_OBJECT_ID, text
from app.san.service import store_san
from app.storage.base import StorageError
from app.storage.service import discover_api, store_storage
from app.vault.client import VaultError
from app.vault.credentials import resolve

logger = structlog.get_logger("dcm.discovery")


def snmp_auth(credential: Credential) -> SnmpAuth:
    secrets = credential.secrets
    if credential.kind == CredentialKind.SNMP_V2C:
        return SnmpV2c(community=secrets["community"])
    return SnmpV3(
        username=secrets.get("username") or credential.username or "",
        auth_protocol=credential.auth_protocol,  # type: ignore[arg-type]
        auth_password=secrets.get("auth_password"),
        priv_protocol=credential.priv_protocol,  # type: ignore[arg-type]
        priv_password=secrets.get("priv_password"),
        context_name=credential.context_name or "",
    )


def ssh_auth(credential: Credential) -> SshAuth:
    secrets = credential.secrets
    return SshAuth(
        username=secrets.get("username") or credential.username or "",
        password=secrets.get("password"),
        private_key=secrets.get("private_key"),
        passphrase=secrets.get("passphrase"),
        enable_secret=secrets.get("enable_secret"),
    )


def merge(results: list[DiscoveryResult]) -> DiscoveryResult:
    """Combine SNMP and SSH results: the first one wins, later ones fill the gaps."""
    merged = dataclasses.replace(results[0])
    for other in results[1:]:
        for field in dataclasses.fields(merged):
            if not getattr(merged, field.name) and getattr(other, field.name):
                setattr(merged, field.name, getattr(other, field.name))
    return merged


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

    results: list[tuple[str, DiscoveryResult]] = []
    errors: list[str] = []
    try:
        if not any(getattr(device, c) for c in CREDENTIAL_COLUMNS):
            errors.append("device has no credential")
        if device.credential_id is not None:
            credential = await db.get(Credential, device.credential_id)
            assert credential is not None
            try:
                await resolve(credential)
                results.append(
                    await asyncio.wait_for(
                        discover_with(
                            device.management_ip, device.snmp_port, snmp_auth(credential)
                        ),
                        timeout=120,
                    )
                )
            except VaultError as exc:
                errors.append(f"SNMP: Vault: {exc}")
            except (SnmpError, TimeoutError) as exc:
                errors.append(f"SNMP: {exc or 'discovery timed out'}")
        if device.ssh_credential_id is not None:
            credential = await db.get(Credential, device.ssh_credential_id)
            assert credential is not None
            host_key = HostKey(expected=device.ssh_host_key, legacy=device.ssh_legacy_algorithms)
            try:
                await resolve(credential)
                results.append(
                    await asyncio.wait_for(
                        discover_ssh(
                            device.management_ip,
                            device.ssh_port,
                            ssh_auth(credential),
                            device.ssh_platform,
                            get_settings().ssh_timeout_seconds,
                            host_key,
                        ),
                        timeout=180,
                    )
                )
                if host_key.new:
                    # Trust on first use: kept once a login with it went through.
                    device.ssh_host_key = host_key.seen
                    device.ssh_host_key_seen_at = datetime.now(UTC)
            except VaultError as exc:
                errors.append(f"SSH: Vault: {exc}")
            except (SshError, TimeoutError) as exc:
                errors.append(f"SSH: {exc or 'discovery timed out'}")
        if device.api_credential_id is not None:
            credential = await db.get(Credential, device.api_credential_id)
            assert credential is not None
            try:
                await resolve(credential)
                collect = discover_compute if is_compute(device.api_platform) else discover_api
                # A large vCenter takes a while (the worker stops a task after 300 s).
                results.append(await asyncio.wait_for(collect(device, credential), timeout=270))
            except VaultError as exc:
                errors.append(f"API: Vault: {exc}")
            except (StorageError, ComputeError, TimeoutError) as exc:
                errors.append(f"API: {exc or 'discovery timed out'}")
    except Exception as exc:  # unexpected: record it and keep the worker alive
        log.exception("discovery crashed")
        device.last_discovery_error = f"internal error: {exc}"
        run.status, run.error = RunStatus.FAILED, f"internal error: {exc}"
    else:
        if results:
            await _store(db, device, run, results, errors, log)
        else:
            message = "; ".join(errors)
            log.warning("discovery failed", error=message)
            device.status = DeviceStatus.UNREACHABLE
            device.last_discovery_error = message
            device.health_status = "unknown"
            run.status, run.error = RunStatus.FAILED, message

    run.finished_at = datetime.now(UTC)
    await db.commit()
    return run


async def _store(
    db: AsyncSession,
    device: Device,
    run: DiscoveryRun,
    results: list[tuple[str, DiscoveryResult]],
    errors: list[str],
    log: structlog.typing.FilteringBoundLogger,
) -> None:
    """Save a successful (possibly partial) discovery."""
    plugin = "+".join(name for name, _ in results)
    result = merge([r for _, r in results])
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
                remote_platform=n.remote_platform,
                protocol=n.protocol,
                remote_device_id=await _match_device(
                    db, device.id, n.remote_system_name, n.remote_management_ip
                ),
            )
        )
    if result.switchports is not None:
        await db.execute(delete(SwitchPort).where(SwitchPort.device_id == device.id))
        db.add_all(
            SwitchPort(device_id=device.id, **dataclasses.asdict(p)) for p in result.switchports
        )
    if result.mac_table is not None:
        await db.execute(delete(MacEntry).where(MacEntry.device_id == device.id))
        db.add_all(MacEntry(device_id=device.id, **dataclasses.asdict(m)) for m in result.mac_table)
    if result.health is not None:
        await _store_health(db, device, result, log)
    if result.storage is not None:
        await store_storage(db, device, result.storage)
    if result.san is not None:
        await store_san(db, device, result.san)
    if result.compute is not None:
        await store_compute(db, device, result.compute)
    if result.hci is not None:
        await store_hci(db, device, result.hci)
    # A partial success keeps the failed method's error visible on the run.
    partial = "; ".join(errors) or None
    device.last_discovery_error = partial
    run.status, run.plugin, run.error = RunStatus.SUCCESS, plugin, partial
    log.info(
        "discovery succeeded",
        plugin=plugin,
        neighbors=len(result.neighbors),
        inventory=len(result.inventory),
        health=device.health_status,
        partial_error=partial,
    )


async def _store_health(
    db: AsyncSession,
    device: Device,
    result: DiscoveryResult,
    log: structlog.typing.FilteringBoundLogger,
) -> None:
    await db.execute(delete(HealthSensor).where(HealthSensor.device_id == device.id))
    for sensor in result.health or ():
        db.add(HealthSensor(device_id=device.id, **dataclasses.asdict(sensor)))
    status = overall_status(result.health)
    if status != device.health_status:
        problems = [
            f"{s.name}: {s.status}"
            for s in result.health or ()
            if s.status in ("warning", "critical")
        ]
        log.warning(
            "device health changed",
            previous=device.health_status,
            current=status,
            problems=problems,
        )
    device.health_status = status
    device.health_checked_at = datetime.now(UTC)
