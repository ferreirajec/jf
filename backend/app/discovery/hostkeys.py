"""SSH host key verification.

Before any credential is sent, the server's host key is fetched over a bare SSH transport
(key exchange only, no authentication) and compared with the key stored on the device:

* ``off``    - any key is accepted (the behaviour of plain Netmiko);
* ``tofu``   - trust on first use: with no stored key the key is accepted and returned so the
  caller stores it; a different key is refused;
* ``strict`` - a stored key is required and must match.

The login itself then runs with the key pinned in a temporary known_hosts file and a
reject policy, so a second connection answered by someone else is refused as well."""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import paramiko

from app.core.config import get_settings


class HostKeyError(Exception):
    """The device's SSH host key is unknown (strict) or not the one stored."""


@dataclass
class HostKey:
    """What a caller knows about a device's key, and what the connection saw."""

    expected: str | None = None  # "ssh-ed25519 AAAA..." as stored on the device
    seen: str | None = None  # the key the device presented
    new: bool = False  # seen for the first time (tofu): the caller should store it


def fingerprint(line: str | None) -> str | None:
    """SHA256 fingerprint as OpenSSH prints it."""
    if not line:
        return None
    try:
        blob = base64.b64decode(line.split()[1])
    except (IndexError, ValueError):
        return None
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def fetch(host: str, port: int, timeout: float) -> str:
    """The server's host key as "type base64". No authentication is attempted."""
    sock = socket.create_connection((host, port), timeout=timeout)
    transport = paramiko.Transport(sock)
    try:
        transport.banner_timeout = timeout
        transport.start_client(timeout=timeout)
        key = transport.get_remote_server_key()
        return f"{key.get_name()} {key.get_base64()}"
    finally:
        transport.close()
        sock.close()


def _same(a: str, b: str) -> bool:
    return a.split()[:2] == b.split()[:2]


def verify(host: str, port: int, key: HostKey, timeout: float, policy: str | None = None) -> None:
    """Fill ``key.seen``; raise HostKeyError when the policy refuses the key."""
    policy = policy or get_settings().ssh_host_key_policy
    if policy == "off":
        return
    seen = fetch(host, port, timeout)
    key.seen = seen
    if key.expected:
        if not _same(key.expected, seen):
            raise HostKeyError(
                f"SSH host key changed for {host}:{port} - expected {fingerprint(key.expected)},"
                f" got {fingerprint(seen)}. If the device was replaced or re-keyed, forget the"
                " stored key and run discovery again."
            )
        return
    if policy == "strict":
        raise HostKeyError(
            f"no SSH host key stored for {host}:{port} (policy strict); the device presents"
            f" {fingerprint(seen)}"
        )
    key.new = True


@contextmanager
def pinned(host: str, port: int, key: HostKey) -> Iterator[dict]:
    """Netmiko parameters that accept only ``key.seen``. Empty when nothing was verified."""
    if not key.seen:
        yield {}
        return
    keytype, blob = key.seen.split()[:2]
    known = paramiko.HostKeys()
    name = host if port == 22 else f"[{host}]:{port}"
    known.add(name, keytype, paramiko.PKey.from_type_string(keytype, base64.b64decode(blob)))
    fd, path = tempfile.mkstemp(prefix="dcm-known-hosts-")
    os.close(fd)
    try:
        known.save(path)
        yield {
            "ssh_strict": True,
            "system_host_keys": False,
            "alt_host_keys": True,
            "alt_key_file": path,
        }
    finally:
        os.unlink(path)
