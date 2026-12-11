"""SSH transport for CLI plugins (Netmiko). Netmiko is synchronous, so a collection runs
in a worker thread."""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass

import paramiko
from netmiko import ConnectHandler, SSHDetect
from netmiko.exceptions import NetmikoBaseException

from app.plugins.base import DiscoveryResult
from app.plugins.registry import get_ssh_plugin, ssh_plugins


class SshError(Exception):
    """The device could not be reached, refused the login or gave unusable output."""


@dataclass(frozen=True)
class SshAuth:
    username: str
    password: str | None = None
    private_key: str | None = None  # PEM / OpenSSH text
    passphrase: str | None = None
    enable_secret: str | None = None

    def __repr__(self) -> str:  # never leak secrets into logs or tracebacks
        return f"SshAuth(username={self.username!r})"


def supported_platforms() -> list[str]:
    return [platform for plugin in ssh_plugins() for platform in plugin.platforms]


def load_private_key(text: str, passphrase: str | None = None) -> paramiko.PKey:
    for key_class in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return key_class.from_private_key(io.StringIO(text), password=passphrase)
        except (paramiko.SSHException, ValueError):
            continue
    raise SshError("private key could not be read (unsupported type or wrong passphrase)")


def _params(host: str, port: int, auth: SshAuth, timeout: float) -> dict:
    params: dict = {
        "host": host,
        "port": port,
        "username": auth.username,
        "password": auth.password or "",
        "secret": auth.enable_secret or "",
        "conn_timeout": timeout,
        "auth_timeout": timeout,
        "banner_timeout": timeout,
        "allow_agent": False,
        "use_keys": False,
    }
    if auth.private_key:
        # Paramiko uses pkey directly; use_keys would make Netmiko look for a key file.
        params["pkey"] = load_private_key(auth.private_key, auth.passphrase)
    return params


def collect(
    host: str, port: int, auth: SshAuth, platform: str | None, timeout: float
) -> tuple[str, dict[str, str]]:
    """Log in, detect the platform when not given, and run the plugin's commands.
    Returns (platform, {command: output})."""
    params = _params(host, port, auth, timeout)
    try:
        if not platform:
            detector = SSHDetect(device_type="autodetect", **params)
            try:
                platform = detector.autodetect()
            finally:
                detector.connection.disconnect()
            if not platform:
                raise SshError(
                    "could not detect the platform; set it on the device "
                    f"({', '.join(supported_platforms())})"
                )
        plugin = get_ssh_plugin(platform)
        if plugin is None:
            raise SshError(f"no SSH plugin for platform {platform!r}")
        with ConnectHandler(device_type=platform, **params) as conn:
            if auth.enable_secret and not conn.check_enable_mode():
                conn.enable()
            outputs = {
                command: conn.send_command(command, read_timeout=max(timeout * 4, 30))
                for command in plugin.commands
            }
    except SshError:
        raise
    except (NetmikoBaseException, paramiko.SSHException, OSError, EOFError, ValueError) as exc:
        raise SshError(f"SSH {type(exc).__name__}: {_first_line(exc)}") from None
    return platform, outputs


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else "no details"


async def discover_ssh(
    host: str, port: int, auth: SshAuth, platform: str | None, timeout: float
) -> tuple[str, DiscoveryResult]:
    """Returns (plugin name, result)."""
    platform, outputs = await asyncio.to_thread(collect, host, port, auth, platform, timeout)
    plugin = get_ssh_plugin(platform)
    assert plugin is not None
    try:
        return plugin.metadata.name, plugin.parse(outputs)
    except Exception as exc:  # TextFSM errors on unexpected output
        raise SshError(f"could not parse the {platform} output: {exc}") from None
