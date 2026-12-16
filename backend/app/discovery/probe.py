"""Connection test: check each method configured on a device (SNMP, SSH, API) with its
credential, step by step, without running a discovery or changing anything stored.

Each method answers with the steps it went through (port open, SSH handshake and host key,
login...) so the operator sees where it stops: unreachable, refused, wrong credential."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from netmiko import ConnectHandler
from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException
from sqlalchemy.ext.asyncio import AsyncSession

from app.compute.base import ComputeError
from app.compute.drivers import driver_for as compute_driver_for
from app.compute.service import is_compute
from app.core.config import get_settings
from app.discovery.hostkeys import HostKey, fetch, fingerprint, pinned
from app.discovery.snmp import SnmpClient, SnmpError, SnmpV2c
from app.discovery.ssh import SshAuth, SshError, _first_line, _params
from app.models import Credential, Device
from app.plugins.registry import get_ssh_plugin
from app.plugins.snmp_generic import SYS_DESCR, SYS_OBJECT_ID, text
from app.storage.base import StorageError
from app.storage.service import driver_for_device
from app.vault.client import VaultError
from app.vault.credentials import resolve

SYS_NAME = "1.3.6.1.2.1.1.5.0"
# Shorter than a discovery: a test answers the operator while they wait.
TCP_TIMEOUT = 5.0
API_TIMEOUT = 15.0
METHOD_TIMEOUT = 60.0


@dataclass
class Step:
    name: str
    ok: bool
    detail: str


@dataclass
class MethodResult:
    method: str  # snmp | ssh | api
    credential: str
    target: str  # host:port
    ok: bool = False
    steps: list[Step] = field(default_factory=list)
    duration_ms: int = 0

    def passed(self, name: str, detail: str) -> None:
        self.steps.append(Step(name, True, detail))

    def failed(self, name: str, detail: str) -> None:
        self.steps.append(Step(name, False, detail))


def _netloc(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


async def _tcp(result: MethodResult, host: str, port: int) -> bool:
    """Is anything listening? Tells a firewall or a wrong port from a refused login."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TCP_TIMEOUT)
    except TimeoutError:
        result.failed(
            "TCP port",
            f"no answer from {_netloc(host, port)} within {TCP_TIMEOUT:.0f} s "
            "(device down, firewall or wrong address)",
        )
        return False
    except OSError as exc:
        reason = exc.strerror or str(exc) or type(exc).__name__
        result.failed("TCP port", f"cannot connect to {_netloc(host, port)}: {reason}")
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    result.passed("TCP port", f"{_netloc(host, port)} is open")
    return True


# --- SNMP -------------------------------------------------------------------------------


async def _snmp(result: MethodResult, device: Device, credential: Credential) -> None:
    from app.discovery.service import snmp_auth

    auth = snmp_auth(credential)
    settings = get_settings()
    client = SnmpClient(
        device.management_ip,
        auth,
        port=device.snmp_port,
        timeout=settings.snmp_timeout_seconds,
        retries=settings.snmp_retries,
    )
    try:
        answer = await client.get(SYS_OBJECT_ID, SYS_NAME, SYS_DESCR)
    except SnmpError as exc:
        detail = str(exc)
        if "timeout" in detail.lower():
            detail += (
                " - the device is down, UDP port blocked, or SNMP not enabled for this address"
            )
            if isinstance(auth, SnmpV2c):
                detail += "; with SNMP v2c a wrong community also gets no answer"
        result.failed("SNMP get (sysName, sysDescr)", detail)
        return
    finally:
        client.close()
    name = text(answer.get(SYS_NAME)) or "?"
    descr = (text(answer.get(SYS_DESCR)) or "").strip().splitlines()
    detail = f"sysName {name}" + (f", {descr[0][:120]}" if descr else "")
    result.passed("SNMP get (sysName, sysDescr)", detail)
    result.ok = True


# --- SSH --------------------------------------------------------------------------------


def _ssh_login(
    result: MethodResult, device: Device, auth: SshAuth, key: HostKey, timeout: float
) -> None:
    """Log in with Netmiko as the discovery does; with the platform set, also enter enable
    mode when the credential has an enable secret."""
    host, port = device.management_ip, device.ssh_port
    plugin = get_ssh_plugin(device.ssh_platform) if device.ssh_platform else None
    device_type = (
        plugin.device_type_for(device.ssh_platform)
        if plugin and device.ssh_platform
        else "terminal_server"
    )
    try:
        with pinned(host, port, key) as extra:
            params = _params(host, port, auth, timeout, extra)
            with ConnectHandler(device_type=device_type, **params) as conn:
                if plugin is None:
                    result.passed(
                        "Login",
                        f"logged in as {auth.username} (SSH platform not set: discovery "
                        "detects it)",
                    )
                    result.ok = True
                    return
                prompt = conn.find_prompt()
                result.passed("Login", f"logged in as {auth.username}, prompt {prompt}")
                if auth.enable_secret:
                    try:
                        if not conn.check_enable_mode():
                            conn.enable()
                        result.passed("Enable mode", conn.find_prompt())
                    except Exception as exc:  # noqa: BLE001 - reported, not raised
                        result.failed("Enable mode", f"enable secret refused: {_first_line(exc)}")
                        return
    except NetmikoAuthenticationException:
        result.failed(
            "Login",
            f"authentication failed: the device refused the user name {auth.username!r} "
            "with this password or key",
        )
        return
    except NetmikoTimeoutException as exc:
        result.failed("Login", f"timed out: {_first_line(exc)}")
        return
    except SshError as exc:  # unreadable private key
        result.failed("Login", str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - every failure is shown to the operator
        result.failed("Login", f"{type(exc).__name__}: {_first_line(exc)}")
        return
    result.ok = True


def _ssh(result: MethodResult, device: Device, auth: SshAuth) -> None:
    timeout = float(get_settings().ssh_timeout_seconds)
    policy = get_settings().ssh_host_key_policy
    host, port = device.management_ip, device.ssh_port
    # The handshake on its own: an old device offering only algorithms the server no longer
    # accepts fails here, before any credential is sent.
    try:
        seen = fetch(host, port, timeout)
    except Exception as exc:  # noqa: BLE001 - every failure is shown to the operator
        result.failed("SSH handshake", f"{type(exc).__name__}: {_first_line(exc)}")
        return
    result.passed("SSH handshake", f"server key {seen.split()[0]} {fingerprint(seen)}")

    key = HostKey(expected=device.ssh_host_key)
    if policy != "off":
        key.seen = seen
        if device.ssh_host_key:
            if device.ssh_host_key.split()[:2] != seen.split()[:2]:
                result.failed(
                    "Host key",
                    f"does not match the stored key {fingerprint(device.ssh_host_key)}: "
                    "discovery refuses to log in. If the device was replaced or re-keyed, "
                    "forget the stored key.",
                )
                return
            result.passed("Host key", "matches the stored key")
        elif policy == "strict":
            result.failed("Host key", "no key stored and the policy is strict")
            return
        else:
            result.passed("Host key", "not stored yet: the next discovery stores it")
    _ssh_login(result, device, auth, key, timeout)


# --- API --------------------------------------------------------------------------------


async def _api(result: MethodResult, device: Device, credential: Credential) -> None:
    if is_compute(device.api_platform):
        secrets = credential.secrets
        driver = compute_driver_for(
            device.api_platform or "",
            device.management_ip,
            device.api_port,
            secrets.get("username") or credential.username or "",
            secrets.get("password", ""),
            device.api_verify_tls,
            API_TIMEOUT,
        )
    else:
        driver = driver_for_device(device, credential, API_TIMEOUT)
    try:
        async with driver:
            detail = await driver.probe()
    except (StorageError, ComputeError) as exc:
        result.failed("Login", str(exc))
        return
    result.passed("Login", detail)
    result.ok = True


# --- all methods ------------------------------------------------------------------------


async def _run(
    method: str, credential: Credential, device: Device, port: int, check
) -> MethodResult:
    result = MethodResult(
        method=method,
        credential=credential.name,
        target=_netloc(device.management_ip, port),
    )
    started = time.monotonic()
    try:
        await resolve(credential)
    except VaultError as exc:
        result.failed("Credential", f"Vault: {exc}")
    else:
        try:
            await asyncio.wait_for(check(result), METHOD_TIMEOUT)
        except TimeoutError:
            result.failed("Timeout", f"no result within {METHOD_TIMEOUT:.0f} s")
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the operator
            result.failed("Error", f"{type(exc).__name__}: {_first_line(exc)}")
    result.duration_ms = int((time.monotonic() - started) * 1000)
    return result


async def check_connections(db: AsyncSession, device: Device) -> list[MethodResult]:
    """Check every method the device has a credential for, at the same time."""
    from app.discovery.service import ssh_auth

    checks = []
    if device.credential_id is not None:
        snmp = await db.get(Credential, device.credential_id)
        assert snmp is not None

        async def check_snmp(r: MethodResult, c: Credential = snmp) -> None:
            await _snmp(r, device, c)

        checks.append(_run("snmp", snmp, device, device.snmp_port, check_snmp))
    if device.ssh_credential_id is not None:
        ssh = await db.get(Credential, device.ssh_credential_id)
        assert ssh is not None

        async def check_ssh(r: MethodResult, c: Credential = ssh) -> None:
            if await _tcp(r, device.management_ip, device.ssh_port):
                # Netmiko blocks: it runs in a thread, on its own result, so a thread still
                # running after the time limit cannot change the answer already sent.
                inner = MethodResult(r.method, r.credential, r.target)
                await asyncio.to_thread(_ssh, inner, device, ssh_auth(c))
                r.steps += inner.steps
                r.ok = inner.ok

        checks.append(_run("ssh", ssh, device, device.ssh_port, check_ssh))
    if device.api_credential_id is not None:
        api = await db.get(Credential, device.api_credential_id)
        assert api is not None

        async def check_api(r: MethodResult, c: Credential = api) -> None:
            if await _tcp(r, device.management_ip, device.api_port):
                await _api(r, device, c)

        checks.append(_run("api", api, device, device.api_port, check_api))
    return list(await asyncio.gather(*checks))
