"""SSH transport for CLI plugins (Netmiko). Netmiko is synchronous, so a collection runs
in a worker thread."""

from __future__ import annotations

import asyncio
import io
import re
from dataclasses import dataclass

import paramiko
from netmiko import ConnectHandler, SSHDetect
from netmiko.exceptions import NetmikoBaseException

from app.discovery.hostkeys import HostKey, HostKeyError, pinned, verify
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


def _params(host: str, port: int, auth: SshAuth, timeout: float, extra: dict | None = None) -> dict:
    params: dict = {
        **(extra or {}),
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


# Answers of a CLI to a command it does not have: kept as empty output, so a plugin can
# send commands that only some releases know.
UNSUPPORTED = re.compile(
    r"^\s*(?:% ?Invalid|% ?Unknown|Syntax error|rbash: .*not found|.*: command not found|"
    r"Invalid command|Unknown command)",
    re.IGNORECASE,
)


def _clean_output(text: str) -> str:
    return "" if UNSUPPORTED.match(text or "") else text


# Fabric OS prompts: "sw1:admin> ", "sw1:FID128:admin> ", "sw1:AD0:admin> ".
BROCADE_PROMPT = re.compile(r"^[\w.-]+:(?:FID\d+:|AD\d+:)?\w+>\s*$")


def _guess_platform(params: dict, prompt_only: bool = False) -> str | None:
    """Platforms SSHDetect does not know (Brocade, old MDS SAN-OS): by the prompt, then by
    asking for the version. With ``prompt_only``, only the prompt is looked at."""
    with ConnectHandler(device_type="terminal_server", **params) as conn:
        conn.write_channel("\r\n")
        output = conn.read_until_pattern(r"[>#$]\s*$", read_timeout=10)
        if BROCADE_PROMPT.match(output.strip().splitlines()[-1] if output.strip() else ""):
            return "brocade_fos"
        if prompt_only:
            return None
        for command in ("version", "show version"):
            output = conn.send_command_timing(command, read_timeout=20, last_read=2)
            if re.search(r"Fabric OS", output):
                return "brocade_fos"
            if re.search(r"\bMDS\b|SAN-OS", output):
                return "cisco_mds"
            if re.search(r"NX-OS", output):
                return "cisco_nxos"
    return None


def collect(
    host: str,
    port: int,
    auth: SshAuth,
    platform: str | None,
    timeout: float,
    host_key: HostKey | None = None,
) -> tuple[str, dict[str, str]]:
    """Check the host key, log in, detect the platform when not given, and run the
    plugin's commands. Returns (platform, {command: output}); ``host_key.seen`` holds the
    key the device presented."""
    host_key = host_key if host_key is not None else HostKey()
    try:
        verify(host, port, host_key, timeout)
        with pinned(host, port, host_key) as extra:
            return _collect(_params(host, port, auth, timeout, extra), auth, platform, timeout)
    except HostKeyError as exc:
        raise SshError(str(exc)) from None
    except SSH_ERRORS as exc:
        raise SshError(ssh_error_text(exc, host_key.legacy)) from None


def _collect(
    params: dict, auth: SshAuth, platform: str | None, timeout: float
) -> tuple[str, dict[str, str]]:
    try:
        if not platform:
            # SSHDetect waits a long time for a prompt it does not know: look first.
            platform = _guess_platform(params, prompt_only=True)
            if not platform:
                detector = SSHDetect(device_type="autodetect", **params)
                try:
                    platform = detector.autodetect()
                finally:
                    detector.connection.disconnect()
                platform = platform or _guess_platform(params)
            if not platform:
                raise SshError(
                    "could not detect the platform; set it on the device "
                    f"({', '.join(supported_platforms())})"
                )
        plugin = get_ssh_plugin(platform)
        if plugin is None:
            raise SshError(f"no SSH plugin for platform {platform!r}")
        with ConnectHandler(device_type=plugin.device_type_for(platform), **params) as conn:
            if auth.enable_secret and not conn.check_enable_mode():
                conn.enable()
            read_timeout = max(timeout * 4, 30)
            outputs = {
                command: _clean_output(conn.send_command(command, read_timeout=read_timeout))
                for command in plugin.commands
            }
            for command in plugin.more_commands(outputs):
                outputs[command] = _clean_output(
                    conn.send_command(command, read_timeout=read_timeout * 2)
                )
    except SshError:
        raise
    except SSH_ERRORS as exc:
        legacy = not params.get("disabled_algorithms")
        raise SshError(ssh_error_text(exc, legacy)) from None
    return platform, outputs


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else "no details"


SSH_ERRORS = (NetmikoBaseException, paramiko.SSHException, OSError, EOFError, ValueError)
LEGACY_HINT = (
    " - the device only offers legacy SSH algorithms (SHA-1 key exchange, ssh-rsa host key,"
    " 3DES or MD5): turn on 'Allow legacy SSH algorithms' on the device, or update its"
    " firmware/SSH settings"
)


def ssh_error_text(exc: BaseException, legacy: bool = False) -> str:
    """One line for an SSH failure, with a hint when the device and DCM share no
    algorithm and legacy ones are not allowed yet."""
    text = f"SSH {type(exc).__name__}: {_first_line(exc)}"  # type: ignore[arg-type]
    if not legacy and "incompatible ssh" in text.lower():
        text += LEGACY_HINT
    return text


async def discover_ssh(
    host: str,
    port: int,
    auth: SshAuth,
    platform: str | None,
    timeout: float,
    host_key: HostKey | None = None,
) -> tuple[str, DiscoveryResult]:
    """Returns (plugin name, result)."""
    platform, outputs = await asyncio.to_thread(
        collect, host, port, auth, platform, timeout, host_key
    )
    plugin = get_ssh_plugin(platform)
    assert plugin is not None
    try:
        return plugin.metadata.name, plugin.parse(outputs)
    except Exception as exc:  # TextFSM errors on unexpected output
        raise SshError(f"could not parse the {platform} output: {exc}") from None
