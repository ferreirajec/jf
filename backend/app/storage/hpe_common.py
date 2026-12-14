"""What the HPE array drivers share: an HTTPS JSON client with a session token, errors
turned into StorageError, and the model names."""

from __future__ import annotations

import ipaddress
from typing import Any

import httpx

from app.storage.base import StorageError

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

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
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
