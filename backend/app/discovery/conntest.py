"""Connection test of a device: SNMP, SSH and API, step by step, without storing anything.

Each protocol the device has a credential for is tried on its own. The steps stop at the
first failure, which carries a hint on what to check. The SSH test also reads the
algorithms the device offers, so a switch that only knows SHA-1 key exchange is told apart
from one that refuses the login."""

from __future__ import annotations

import asyncio
import socket
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import paramiko
from netmiko import ConnectHandler
from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException

from app.core.config import get_settings
from app.discovery.hostkeys import (
    LEGACY_ALGORITHMS,
    HostKey,
    HostKeyError,
    fingerprint,
    pinned,
    verify,
)
from app.discovery.snmp import SnmpAuth, SnmpClient, SnmpError
from app.discovery.ssh import SSH_ERRORS, SshAuth, _first_line, _params, ssh_error_text
from app.plugins.registry import get_ssh_plugin
from app.plugins.snmp_generic import SYS_DESCR, SYS_OBJECT_ID, text

SYS_NAME = "1.3.6.1.2.1.1.5.0"
Protocol = Literal["snmp", "ssh", "api"]


@dataclass
class Step:
    name: str
    ok: bool
    detail: str
    warning: bool = False  # passed, but worth a look (legacy algorithms, new host key)


@dataclass
class ProtocolResult:
    protocol: Protocol
    ok: bool = True
    steps: list[Step] = field(default_factory=list)
    hint: str | None = None
    elapsed_ms: int = 0

    def passed(self, name: str, detail: str, warning: bool = False) -> None:
        self.steps.append(Step(name, True, detail, warning))

    def failed(self, name: str, detail: str, hint: str | None = None) -> None:
        self.ok = False
        self.steps.append(Step(name, False, detail))
        self.hint = hint


class Stop(Exception):
    """A step failed: the protocol's remaining steps are not tried."""


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def tcp_check(result: ProtocolResult, host: str, port: int, timeout: float) -> None:
    start = time.monotonic()
    try:
        socket.create_connection((host, port), timeout=timeout).close()
    except TimeoutError:
        result.failed(
            "TCP connection",
            f"no answer from {host}:{port} within {timeout:g} s",
            "check that the device is up, the address and port, and that no firewall or ACL "
            "drops traffic from the DCM server",
        )
        raise Stop from None
    except ConnectionRefusedError:
        result.failed(
            "TCP connection",
            f"{host}:{port} refused the connection",
            "the device answers but nothing listens on that port: check the port and that the "
            "service (SSH server, HTTPS API, WinRM) is enabled",
        )
        raise Stop from None
    except OSError as exc:
        result.failed("TCP connection", f"{host}:{port}: {exc}", "check the address and routing")
        raise Stop from None
    result.passed("TCP connection", f"port {port} open ({_ms(start)} ms)")


# --- SNMP ------------------------------------------------------------------------------


async def test_snmp(host: str, port: int, auth: SnmpAuth) -> ProtocolResult:
    result = ProtocolResult("snmp")
    start = time.monotonic()
    settings = get_settings()
    client = SnmpClient(
        host, auth, port=port, timeout=settings.snmp_timeout_seconds, retries=settings.snmp_retries
    )
    try:
        values = await client.get(SYS_NAME, SYS_DESCR, SYS_OBJECT_ID)
    except SnmpError as exc:
        message = str(exc) or "no answer"
        if "timeout" in message.lower() or "no snmp response" in message.lower():
            hint = (
                f"nothing answered on UDP {port}: check the community (v2c) or the user and "
                "passwords (v3), that SNMP is on and its ACL allows the DCM server, and that "
                f"UDP {port} is open on the way"
            )
        elif "unknown" in message.lower() or "wrong" in message.lower():
            hint = "the device refused the SNMPv3 user: check its name, protocols and passwords"
        else:
            hint = None
        result.failed("SNMP get (sysName, sysDescr)", message, hint)
    except Exception as exc:  # noqa: BLE001 - pysnmp raises plain errors for odd answers
        result.failed("SNMP get (sysName, sysDescr)", f"{type(exc).__name__}: {exc}")
    else:
        descr = (text(values.get(SYS_DESCR)) or "").strip().splitlines()
        result.passed(
            "SNMP get (sysName, sysDescr)",
            f"{text(values.get(SYS_NAME)) or '(no sysName)'}"
            + (f" - {descr[0][:120]}" if descr else ""),
        )
    finally:
        client.close()
        result.elapsed_ms = _ms(start)
    return result


# --- SSH -------------------------------------------------------------------------------


@dataclass
class ServerOffer:
    banner: str
    kex: list[str]
    host_keys: list[str]
    ciphers: list[str]
    macs: list[str]


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise EOFError("the device closed the connection")
        data += chunk
    return data


def read_offer(host: str, port: int, timeout: float) -> ServerOffer:
    """The device's SSH banner and the algorithms of its first KEXINIT (sent in clear, before
    any key exchange). Nothing is negotiated and no credential is sent."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        buffer = b""
        banner = ""
        while not banner:
            while b"\n" not in buffer:
                chunk = sock.recv(256)
                if not chunk:
                    raise EOFError("the device closed the connection before its SSH banner")
                buffer += chunk
                if len(buffer) > 8192:
                    raise ValueError("no SSH banner (is this an SSH server?)")
            line, buffer = buffer.split(b"\n", 1)
            if line.startswith(b"SSH-"):
                banner = line.decode("ascii", "replace").strip()
        sock.sendall(b"SSH-2.0-DCM_connection_test\r\n")
        while len(buffer) < 5:
            buffer += _recv_exact(sock, 5 - len(buffer))
        length, padding = struct.unpack(">IB", buffer[:5])
        if length > 35000:
            raise ValueError("unexpected SSH packet")
        rest = buffer[5:]
        if len(rest) < length - 1:
            rest += _recv_exact(sock, length - 1 - len(rest))
        payload = rest[: length - 1 - padding]
    if not payload or payload[0] != 20:  # SSH_MSG_KEXINIT
        raise ValueError("the device did not start the key exchange")
    lists: list[list[str]] = []
    offset = 17  # message type + 16-byte cookie
    for _ in range(10):
        (size,) = struct.unpack(">I", payload[offset : offset + 4])
        offset += 4
        names = payload[offset : offset + size].decode("ascii", "replace")
        offset += size
        lists.append([n for n in names.split(",") if n])
    return ServerOffer(banner, lists[0], lists[1], lists[2], lists[4])


def _ours(kind: str) -> list[str]:
    preferred = {
        "kex": paramiko.Transport._preferred_kex,
        "keys": paramiko.Transport._preferred_keys,
        "ciphers": paramiko.Transport._preferred_ciphers,
        "macs": paramiko.Transport._preferred_macs,
    }[kind]
    return list(preferred)


def algorithm_check(offer: ServerOffer, legacy: bool) -> tuple[bool, str, bool, str | None]:
    """(ok, detail, warning, hint) of the algorithms DCM and the device have in common."""
    chosen: list[str] = []
    old: list[str] = []
    missing: list[str] = []
    for kind, label, theirs in (
        ("kex", "key exchange", offer.kex),
        ("keys", "host key", offer.host_keys),
        ("ciphers", "cipher", offer.ciphers),
        ("macs", "MAC", offer.macs),
    ):
        legacy_names = set(LEGACY_ALGORITHMS.get(kind, ()))
        modern = [a for a in _ours(kind) if a not in legacy_names and a in theirs]
        if modern:
            chosen.append(f"{label} {modern[0]}")
            continue
        older = [a for a in _ours(kind) if a in legacy_names and a in theirs]
        if older:
            old.append(f"{label} {older[0]}")
            continue
        missing.append(f"{label} (device offers: {', '.join(theirs) or 'none'})")
    if missing:
        return (
            False,
            "no algorithm in common for " + "; ".join(missing),
            False,
            "the device's SSH server is too old or restricted for DCM; update its firmware or "
            "SSH settings (on Cisco IOS: 'ip ssh version 2' and an RSA key of 2048 bits or more)",
        )
    if old and not legacy:
        return (
            False,
            "the device only offers legacy algorithms for " + ", ".join(old),
            False,
            "turn on 'Allow legacy SSH algorithms' on the device (old IOS, NX-OS, SAN-OS and "
            "Fabric OS releases), or update its firmware to get SHA-2 key exchange",
        )
    if old:
        return True, "uses legacy algorithms: " + ", ".join(old + chosen), True, None
    return True, ", ".join(chosen), False, None


def _login(host: str, port: int, auth: SshAuth, platform: str | None, extra: dict, timeout: float):
    plugin = get_ssh_plugin(platform) if platform else None
    device_type = plugin.device_type_for(platform) if plugin and platform else "terminal_server"
    params = _params(host, port, auth, timeout, extra)
    with ConnectHandler(device_type=device_type, **params) as conn:
        if device_type == "terminal_server":
            conn.write_channel("\r\n")
            output = conn.read_until_pattern(r"[>#$%]\s*$", read_timeout=timeout)
            lines = output.strip().splitlines()
            prompt = lines[-1].strip() if lines else ""
        else:
            prompt = conn.find_prompt()
        enable = None
        if plugin and auth.enable_secret:
            if not conn.check_enable_mode():
                conn.enable()
            enable = conn.check_enable_mode()
        return prompt, enable


def test_ssh(
    host: str,
    port: int,
    auth: SshAuth | None,
    platform: str | None,
    stored_key: str | None,
    legacy: bool,
    timeout: float,
) -> ProtocolResult:
    result = ProtocolResult("ssh")
    start = time.monotonic()
    try:
        tcp_check(result, host, port, timeout)
        _ssh_steps(result, host, port, auth, platform, stored_key, legacy, timeout)
    except Stop:
        pass
    result.elapsed_ms = _ms(start)
    return result


def _ssh_steps(result, host, port, auth, platform, stored_key, legacy, timeout) -> None:
    try:
        offer = read_offer(host, port, timeout)
    except (OSError, EOFError, ValueError, struct.error) as exc:
        result.failed(
            "SSH banner and algorithms",
            f"{type(exc).__name__}: {_first_line(exc)}",
            "the port answers but not as an SSH server, or the device dropped the session "
            "(too many sessions, or an access-class / ACL on its VTY lines)",
        )
        raise Stop from None
    ok, detail, warning, hint = algorithm_check(offer, legacy)
    if not ok:
        result.failed("SSH banner and algorithms", f"{offer.banner}: {detail}", hint)
        raise Stop
    result.passed("SSH banner and algorithms", f"{offer.banner}: {detail}", warning)

    key = HostKey(expected=stored_key, legacy=legacy)
    policy = get_settings().ssh_host_key_policy
    try:
        verify(host, port, key, timeout)
    except HostKeyError as exc:
        result.failed(
            "Host key",
            str(exc),
            "if the device was replaced or its key regenerated, forget the stored key on the "
            "device page; otherwise someone may be answering in its place",
        )
        raise Stop from None
    except SSH_ERRORS as exc:
        result.failed("Host key", ssh_error_text(exc, legacy))
        raise Stop from None
    if policy == "off":
        result.passed("Host key", "not checked (SSH_HOST_KEY_POLICY=off)", True)
    elif key.new:
        result.passed(
            "Host key",
            f"{fingerprint(key.seen)} - not stored yet: kept at the next discovery",
            True,
        )
    else:
        result.passed("Host key", f"{fingerprint(key.seen)} - matches the stored key")

    if auth is None:
        result.failed("Login", "no SSH credential on the device", "choose an SSH credential")
        raise Stop
    try:
        with pinned(host, port, key) as extra:
            prompt, enable = _login(host, port, auth, platform, extra, timeout)
    except NetmikoAuthenticationException:
        result.failed(
            "Login",
            f"the device refused user {auth.username!r}",
            "check the user name and password or key of the SSH credential, and the device's "
            "AAA (local user, TACACS+/RADIUS reachable)",
        )
        raise Stop from None
    except NetmikoTimeoutException as exc:
        result.failed(
            "Login",
            _first_line(exc),
            "the login started but no prompt came back; check the platform chosen on the device",
        )
        raise Stop from None
    except SSH_ERRORS as exc:
        result.failed("Login", ssh_error_text(exc, legacy))
        raise Stop from None
    detail = f"logged in as {auth.username}, prompt {prompt!r}"
    if not platform:
        detail += " (platform: autodetect at discovery)"
    result.passed("Login", detail)
    if enable is False:
        result.failed(
            "Enable mode",
            "the enable secret was not accepted",
            "check the enable secret of the SSH credential",
        )
    elif enable:
        result.passed("Enable mode", "privileged mode reached")


# --- API -------------------------------------------------------------------------------


async def test_api(
    host: str,
    port: int,
    platform: str | None,
    open_driver: Callable[[], Any],
    errors: tuple[type[BaseException], ...],
    timeout: float,
) -> ProtocolResult:
    result = ProtocolResult("api")
    start = time.monotonic()
    try:
        await asyncio.to_thread(tcp_check, result, host, port, timeout)
        try:
            async with open_driver() as driver:
                detail = await driver.probe()
        except errors as exc:
            message = str(exc) or type(exc).__name__
            low = message.lower()
            if "certificate" in low or "certificate_verify_failed" in low:
                hint = (
                    "install the device's CA on the DCM server, or turn off 'Verify TLS "
                    "certificate' for this device"
                )
            elif "refused" in low or "401" in low or "403" in low or "password" in low:
                hint = "check the user name and password of the API credential, and its role"
            else:
                hint = "check that the API platform matches the device"
            result.failed(f"API login ({platform or 'netapp_ontap'})", message, hint)
            raise Stop from None
        result.passed(f"API login ({platform or 'netapp_ontap'})", detail)
    except Stop:
        pass
    result.elapsed_ms = _ms(start)
    return result


async def guarded(
    protocol: Protocol, work: Awaitable[ProtocolResult], timeout: float
) -> ProtocolResult:
    """A protocol's test with an overall time limit and no unexpected exception."""
    try:
        return await asyncio.wait_for(work, timeout)
    except TimeoutError:
        result = ProtocolResult(protocol)
        result.failed("Test", f"no result within {timeout:g} s", "the device is too slow to answer")
        return result
    except Exception as exc:  # noqa: BLE001 - shown to the user, never a 500
        result = ProtocolResult(protocol)
        result.failed("Test", f"{type(exc).__name__}: {_first_line(exc)}")
        return result


# --- a device --------------------------------------------------------------------------

FIELDS = (
    "management_ip",
    "credential_id",
    "snmp_port",
    "ssh_credential_id",
    "ssh_port",
    "ssh_platform",
    "ssh_legacy_algorithms",
    "api_credential_id",
    "api_port",
    "api_platform",
    "api_verify_tls",
)


@dataclass
class Target:
    """The settings tested: the device's, or those of its form before they are saved."""

    management_ip: str
    credential_id: int | None
    snmp_port: int
    ssh_credential_id: int | None
    ssh_port: int
    ssh_platform: str | None
    ssh_legacy_algorithms: bool
    api_credential_id: int | None
    api_port: int
    api_platform: str | None
    api_verify_tls: bool
    ssh_host_key: str | None = None


def target_of(device: Any, overrides: dict) -> Target:
    values = {name: getattr(device, name) for name in FIELDS}
    values.update({k: v for k, v in overrides.items() if k in FIELDS})
    values["management_ip"] = str(values["management_ip"])
    same_server = (
        values["management_ip"] == device.management_ip and values["ssh_port"] == device.ssh_port
    )
    # Another address or port is another SSH server: its key is not the stored one.
    return Target(**values, ssh_host_key=device.ssh_host_key if same_server else None)


async def test_target(db: Any, target: Target) -> list[ProtocolResult]:
    """Test every protocol the target has a credential for, at the same time."""
    from app.compute.base import ComputeError
    from app.compute.drivers import driver_for as compute_driver_for
    from app.compute.service import is_compute
    from app.discovery.service import snmp_auth, ssh_auth
    from app.models import Credential
    from app.storage.base import StorageError
    from app.storage.service import driver_for_device
    from app.vault.client import VaultError
    from app.vault.credentials import resolve

    settings = get_settings()
    timeout = float(settings.ssh_timeout_seconds)
    host = target.management_ip

    async def credential(protocol: Protocol, credential_id: int):
        item = await db.get(Credential, credential_id)
        try:
            await resolve(item)
        except VaultError as exc:
            result = ProtocolResult(protocol)
            result.failed(
                "Credential", f"Vault: {exc}", "check that Vault is reachable and the secret path"
            )
            return None, result
        return item, None

    work: list[Awaitable[ProtocolResult]] = []
    if target.credential_id is not None:
        item, failure = await credential("snmp", target.credential_id)
        if failure:
            work.append(_done(failure))
        else:
            work.append(guarded("snmp", test_snmp(host, target.snmp_port, snmp_auth(item)), 60))
    if target.ssh_credential_id is not None:
        item, failure = await credential("ssh", target.ssh_credential_id)
        if failure:
            work.append(_done(failure))
        else:
            work.append(
                guarded(
                    "ssh",
                    asyncio.to_thread(
                        test_ssh,
                        host,
                        target.ssh_port,
                        ssh_auth(item),
                        target.ssh_platform,
                        target.ssh_host_key,
                        target.ssh_legacy_algorithms,
                        timeout,
                    ),
                    timeout * 5 + 30,
                )
            )
    if target.api_credential_id is not None:
        item, failure = await credential("api", target.api_credential_id)
        if failure:
            work.append(_done(failure))
        else:
            if is_compute(target.api_platform):
                secrets = item.secrets

                def opener(item=item, secrets=secrets):
                    return compute_driver_for(
                        target.api_platform or "",
                        host,
                        target.api_port,
                        secrets.get("username") or item.username or "",
                        secrets.get("password", ""),
                        target.api_verify_tls,
                        timeout,
                    )

                errors: tuple[type[BaseException], ...] = (ComputeError,)
            else:

                def opener(item=item):
                    return driver_for_device(target, item, timeout)  # type: ignore[arg-type]

                errors = (StorageError,)
            work.append(
                guarded(
                    "api",
                    test_api(host, target.api_port, target.api_platform, opener, errors, timeout),
                    timeout * 4 + 30,
                )
            )
    return list(await asyncio.gather(*work))


async def _done(result: ProtocolResult) -> ProtocolResult:
    return result
