"""HashiCorp Vault: read credential secrets from a KV engine (version 1 or 2).

Authentication by token or AppRole; the AppRole token is renewed by logging in again
before it expires (or after Vault answers 403). Secrets are cached in memory for
``VAULT_CACHE_SECONDS`` so a discovery of many devices sharing a credential reads Vault
once. Secret values are never logged nor put in error messages."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import httpx

from app.core.config import get_settings

# Path segments: letters, digits and . _ - @; no "..", no empty segment.
PATH = re.compile(r"^(?!.*(?:^|/)\.\.?(?:/|$))[\w.@-]+(?:/[\w.@-]+)*$")


class VaultError(Exception):
    """Vault is not configured, unreachable, refused the login, or has no such secret."""


@dataclass
class _State:
    token: str | None = None
    token_expires: float = 0.0  # monotonic; 0: does not expire (static token)
    cache: dict | None = None


_state = _State(cache={})


def configured() -> bool:
    return bool(get_settings().vault_addr)


def check_path(path: str, what: str = "path") -> str:
    path = path.strip().strip("/")
    if not PATH.match(path):
        raise ValueError(f"invalid Vault {what} {path!r}")
    return path


def reset() -> None:
    """Forget the token and the cached secrets (settings changed, tests)."""
    _state.token = None
    _state.token_expires = 0.0
    _state.cache = {}


def _client() -> httpx.AsyncClient:
    s = get_settings()
    verify: bool | str = s.vault_ca_cert or s.vault_verify_tls
    headers = {"X-Vault-Request": "true"}
    if s.vault_namespace:
        headers["X-Vault-Namespace"] = s.vault_namespace
    return httpx.AsyncClient(
        base_url=(s.vault_addr or "").rstrip("/"),
        verify=verify,
        timeout=s.vault_timeout_seconds,
        headers=headers,
    )


def _errors(response: httpx.Response) -> str:
    try:
        errors = response.json().get("errors") or []
    except ValueError:
        errors = []
    # Vault wraps errors as "1 error occurred:\n\t* permission denied\n\n".
    text = "; ".join(" ".join(str(e).replace("1 error occurred:", "").split()) for e in errors)
    return text.strip("* ")[:300] or f"HTTP {response.status_code}"


async def _login(client: httpx.AsyncClient) -> str:
    s = get_settings()
    if s.vault_auth_method == "token":
        if not s.vault_token:
            raise VaultError("VAULT_TOKEN is not set")
        return s.vault_token
    if not s.vault_role_id or not s.vault_secret_id:
        raise VaultError("VAULT_ROLE_ID and VAULT_SECRET_ID are required for AppRole")
    mount = check_path(s.vault_approle_mount, "AppRole mount")
    response = await client.post(
        f"/v1/auth/{mount}/login",
        json={"role_id": s.vault_role_id, "secret_id": s.vault_secret_id},
    )
    if response.status_code != 200:
        raise VaultError(f"AppRole login refused: {_errors(response)}")
    auth = response.json()["auth"]
    lease = int(auth.get("lease_duration") or 0)
    # Log in again a little before the token expires.
    _state.token_expires = time.monotonic() + max(lease - 30, lease / 2) if lease else 0.0
    return auth["client_token"]


async def _token(client: httpx.AsyncClient) -> str:
    if _state.token and (not _state.token_expires or time.monotonic() < _state.token_expires):
        return _state.token
    _state.token = await _login(client)
    return _state.token


async def _get(client: httpx.AsyncClient, url: str) -> httpx.Response:
    response = await client.get(url, headers={"X-Vault-Token": await _token(client)})
    if response.status_code == 403 and get_settings().vault_auth_method == "approle":
        _state.token = None  # expired or revoked: log in once more
        response = await client.get(url, headers={"X-Vault-Token": await _token(client)})
    return response


async def read(path: str, mount: str | None = None, use_cache: bool = True) -> dict[str, str]:
    """The key/value pairs of the secret at ``path`` of the KV ``mount``."""
    s = get_settings()
    if not s.vault_addr:
        raise VaultError("Vault is not configured (VAULT_ADDR)")
    path = check_path(path)
    mount = check_path(mount or s.vault_kv_mount, "mount")
    key = (mount, path, s.vault_kv_version)
    cache = _state.cache if _state.cache is not None else {}
    if use_cache and key in cache and cache[key][0] > time.monotonic():
        return dict(cache[key][1])
    url = f"/v1/{mount}/data/{path}" if s.vault_kv_version == 2 else f"/v1/{mount}/{path}"
    try:
        async with _client() as client:
            response = await _get(client, url)
    except httpx.HTTPError as exc:
        raise VaultError(f"Vault unreachable: {type(exc).__name__}: {exc}") from None
    if response.status_code == 404:
        raise VaultError(f"no secret at {mount}/{path}")
    if response.status_code == 403:
        raise VaultError(f"permission denied reading {mount}/{path}: {_errors(response)}")
    if response.status_code != 200:
        raise VaultError(f"reading {mount}/{path}: {_errors(response)}")
    data = response.json().get("data") or {}
    if s.vault_kv_version == 2:
        data = data.get("data") or {}  # null when the latest version is deleted
    if not data:
        raise VaultError(f"the secret at {mount}/{path} is empty or deleted")
    values = {str(k): str(v) for k, v in data.items() if v is not None}
    if s.vault_cache_seconds > 0:
        cache[key] = (time.monotonic() + s.vault_cache_seconds, values)
    return dict(values)


async def status() -> dict:
    """What the admin page shows: configured, reachable, sealed, version, login works."""
    s = get_settings()
    out: dict = {
        "configured": bool(s.vault_addr),
        "address": s.vault_addr,
        "auth_method": s.vault_auth_method,
        "namespace": s.vault_namespace,
        "kv_mount": s.vault_kv_mount,
        "kv_version": s.vault_kv_version,
        "reachable": False,
        "sealed": None,
        "version": None,
        "authenticated": False,
        "error": None,
    }
    if not s.vault_addr:
        return out
    try:
        async with _client() as client:
            health = await client.get(
                "/v1/sys/health", params={"standbyok": "true", "perfstandbyok": "true"}
            )
            body = health.json() if health.content else {}
            out["reachable"] = True
            out["sealed"] = body.get("sealed")
            out["version"] = body.get("version")
            if body.get("sealed"):
                out["error"] = "Vault is sealed"
                return out
            response = await _get(client, "/v1/auth/token/lookup-self")
            out["authenticated"] = response.status_code == 200
            if response.status_code != 200:
                out["error"] = f"login: {_errors(response)}"
    except VaultError as exc:
        out["error"] = str(exc)
    except (httpx.HTTPError, ValueError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out
