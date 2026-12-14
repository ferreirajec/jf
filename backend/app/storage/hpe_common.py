"""What the HPE array drivers share: an HTTPS JSON client with a session token, errors
turned into StorageError, and the model names."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from typing import Any

import httpx

from app.compute.base import norm_wwn
from app.storage.base import StorageError, gib

MIB = 1024**2


class HpeRestClient:
    """An HTTPS JSON client for an array API that hands out a session token."""

    token_header = ""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        verify_tls: bool = True,
        timeout: float = 30,
    ):
        netloc = f"[{host}]" if ":" in host else host
        self.host = host
        self.username, self._password = username, password
        self.client = httpx.AsyncClient(
            base_url=f"https://{netloc}:{port}",
            verify=verify_tls,
            timeout=timeout,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        self.token: str | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: object) -> None:
        try:
            await self.logout()
        except Exception:  # noqa: BLE001 - closing a session is best effort
            pass
        await self.client.aclose()

    async def login(self) -> None:
        raise NotImplementedError

    async def logout(self) -> None:
        return None

    def error_text(self, body: Any) -> str | None:
        return None

    async def request(self, method: str, path: str, missing_ok: bool = False, **kwargs: Any) -> Any:
        """The decoded JSON answer; None for a 404 when ``missing_ok``."""
        if self.token is None and not getattr(self, "_logging_in", False):
            self._logging_in = True
            try:
                await self.login()
            finally:
                self._logging_in = False
        headers = {self.token_header: self.token} if self.token else {}
        try:
            response = await self.client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise StorageError(f"{type(exc).__name__}: {exc or 'no answer'}") from None
        if (
            response.status_code in (401, 403)
            and "/credentials" not in path
            and "/tokens" not in path
        ):
            raise StorageError(
                f"{method} {path}: the array refused the request (HTTP {response.status_code}); "
                "check the credential and its role"
            )
        if response.status_code == 404 and missing_ok:
            return None
        if response.status_code >= 400:
            try:
                message = self.error_text(response.json())
            except ValueError:
                message = None
            raise StorageError(
                f"{method} {path}: {message or response.text or response.reason_phrase} "
                f"(HTTP {response.status_code})"
            )
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            raise StorageError(f"{method} {path}: the answer is not JSON") from None


def mib_of(size_bytes: int) -> int:
    """Bytes to whole MiB, rounded up: the arrays take sizes in MiB."""
    return -(-size_bytes // MIB)


IQN = re.compile(r"^(iqn\.\d{4}-\d{2}\.[^\s]+|eui\.[0-9a-f]{16}|naa\.[0-9a-f]{16,32})$")


def initiator_list(protocol: str, initiators: Sequence[str]) -> list[str]:
    """The host initiators of a request, checked: iSCSI names (iqn., eui.) in lower case, or
    FC WWPNs as 16 hex digits, colon separated."""
    out: list[str] = []
    for raw in initiators:
        value = raw.strip()
        if protocol == "fc":
            wwpn = norm_wwn(value)
            if not wwpn:
                raise StorageError(f"{raw!r} is not a Fibre Channel WWPN")
            value = wwpn
        else:
            value = value.lower()
            if not IQN.match(value):
                raise StorageError(f"{raw!r} is not an iSCSI initiator name (iqn.…)")
        if value not in out:
            out.append(value)
    if not out:
        raise StorageError("no host initiators given")
    return out


def thin_room(name: str, size: int | None, used: int | None, max_usage: float) -> str:
    """Thin volumes take space as they are written: creating or growing one does not change
    the pool's usage now, but a pool past the limit takes no new volumes."""
    if not size:
        return f"{name}: capacity unknown"
    percent = (used or 0) / size * 100
    if percent > max_usage:
        raise StorageError(f"{name} is {percent:.0f}% full (limit {max_usage:.0f}%)")
    free = size - (used or 0)
    return f"{name}: {percent:.0f}% used, {gib(free)} free (thin provisioned)"


def in_subnet(address: str | None, network: str | None, netmask: str | None) -> bool:
    if not address or not network:
        return False
    try:
        net = ipaddress.ip_network(f"{network}/{netmask}" if netmask else network, strict=False)
        return ipaddress.ip_address(address) in net
    except ValueError:
        return False


def mib(value: Any) -> int | None:
    return int(value) * MIB if isinstance(value, (int, float)) else None
