import pytest

from app.core.config import get_settings
from app.vault import client as vault_client
from app.vault.client import VaultError, check_path, read
from tests import sshsim, vaultsim
from tests.test_discovery import _credential, _device, _discover
from tests.test_storage import _array

SSH_SECRET = {
    "username": sshsim.SSH_USER,
    "password": sshsim.SSH_PASSWORD,
    "enable_secret": sshsim.ENABLE_SECRET,
}


def test_paths():
    assert check_path("/network/core-sw/") == "network/core-sw"
    assert check_path("dcm/sw-01@lab") == "dcm/sw-01@lab"
    for bad in ("a/../b", "..", "a b", "a//b", "", "a?x=1", "a#b"):
        with pytest.raises(ValueError):
            check_path(bad)


async def test_read_kv2_kv1_and_cache(vault, monkeypatch):
    vault.put("secret", "network/ios", {"password": "p1", "port": 22})
    vault.put("kv1", "legacy/sw", {"community": "c1"})
    assert await read("network/ios") == {"password": "p1", "port": "22"}
    assert await read("network/ios") == {"password": "p1", "port": "22"}
    assert vault.reads == ["secret/network/ios"]  # the second read came from the cache

    vault.put("secret", "network/ios", {"password": "p2"})  # rotated in Vault
    assert (await read("network/ios"))["password"] == "p1"  # cached
    assert (await read("network/ios", use_cache=False))["password"] == "p2"

    with pytest.raises(VaultError, match="no secret at secret/nothing"):
        await read("nothing")
    with pytest.raises(VaultError, match="permission denied"):
        await read("x", mount="no-such-mount")

    vault.put("secret", "deleted", None)
    with pytest.raises(VaultError, match="no secret at secret/deleted"):
        await read("deleted", use_cache=False)

    settings = get_settings()
    monkeypatch.setattr(settings, "vault_kv_version", 1)
    monkeypatch.setattr(settings, "vault_kv_mount", "kv1")
    assert await read("legacy/sw") == {"community": "c1"}


async def test_approle_and_namespace(vault, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_auth_method", "approle")
    monkeypatch.setattr(settings, "vault_role_id", vaultsim.ROLE_ID)
    monkeypatch.setattr(settings, "vault_secret_id", "wrong")
    vault.put("secret", "dcm/a", {"password": "x"})
    with pytest.raises(VaultError, match="AppRole login refused: invalid role or secret ID"):
        await read("dcm/a")

    monkeypatch.setattr(settings, "vault_secret_id", vaultsim.SECRET_ID)
    vault_client.reset()
    assert await read("dcm/a", use_cache=False) == {"password": "x"}
    assert vault.logins == 1
    await read("dcm/a", use_cache=False)
    assert vault.logins == 1  # the token is reused

    # The token was revoked / expired early: one new login, then the read goes through.
    vault.tokens.clear()
    assert await read("dcm/a", use_cache=False) == {"password": "x"}
    assert vault.logins == 2

    # The policy only allows dcm/: anything else is refused.
    vault.approle_paths = ["secret/dcm/"]
    vault.put("secret", "other/b", {"password": "y"})
    with pytest.raises(VaultError, match="permission denied reading secret/other/b"):
        await read("other/b")

    vault.namespace = "admin/dcm"
    with pytest.raises(VaultError, match="permission denied"):
        await read("dcm/a", use_cache=False)
    monkeypatch.setattr(settings, "vault_namespace", "admin/dcm")
    vault_client.reset()
    assert await read("dcm/a", use_cache=False) == {"password": "x"}


async def test_not_configured_and_unreachable(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_addr", None)
    with pytest.raises(VaultError, match="not configured"):
        await read("a")
    monkeypatch.setattr(settings, "vault_addr", "http://127.0.0.1:1")
    monkeypatch.setattr(settings, "vault_token", "t")
    with pytest.raises(VaultError, match="Vault unreachable"):
        await read("a")


async def test_status(client, admin_headers, vault, monkeypatch):
    r = await client.get("/api/v1/vault/status", headers=admin_headers)
    s = r.json()
    assert (s["configured"], s["reachable"], s["sealed"], s["authenticated"]) == (
        True,
        True,
        False,
        True,
    )
    assert s["version"] == "1.18.0" and s["error"] is None

    monkeypatch.setattr(get_settings(), "vault_token", "bad-token")
    vault_client.reset()
    s = (await client.get("/api/v1/vault/status", headers=admin_headers)).json()
    assert s["authenticated"] is False and "permission denied" in s["error"]

    vault.sealed = True
    s = (await client.get("/api/v1/vault/status", headers=admin_headers)).json()
    assert s["sealed"] is True and s["error"] == "Vault is sealed"

    monkeypatch.setattr(get_settings(), "vault_addr", None)
    s = (await client.get("/api/v1/vault/status", headers=admin_headers)).json()
    assert s["configured"] is False and s["reachable"] is False


async def test_credential_api(client, admin_headers, vault):
    url = "/api/v1/credentials"
    vault.put("secret", "dcm/ssh-core", SSH_SECRET)

    # The secrets come from Vault: sending them too is refused.
    r = await client.post(
        url,
        headers=admin_headers,
        json={"name": "x", "kind": "ssh", "vault_path": "dcm/ssh-core", "password": "p"},
    )
    assert r.status_code == 422 and "do not send password" in r.text
    r = await client.post(
        url, headers=admin_headers, json={"name": "x", "kind": "ssh", "vault_path": "../etc"}
    )
    assert r.status_code == 422

    # Saved only when the Vault secret exists and is complete for the kind.
    r = await client.post(
        url, headers=admin_headers, json={"name": "x", "kind": "ssh", "vault_path": "dcm/none"}
    )
    assert r.status_code == 422 and "no secret at secret/dcm/none" in r.text
    vault.put("secret", "dcm/half", {"username": "netops"})
    r = await client.post(
        url, headers=admin_headers, json={"name": "x", "kind": "ssh", "vault_path": "dcm/half"}
    )
    assert r.status_code == 422 and "SSH needs a password or a private key" in r.text

    r = await client.post(
        url,
        headers=admin_headers,
        json={"name": "core-ssh", "kind": "ssh", "vault_path": "/dcm/ssh-core/"},
    )
    assert r.status_code == 201, r.text
    c = r.json()
    assert (c["secret_source"], c["vault_path"], c["vault_mount"], c["secret_fields"]) == (
        "vault",
        "dcm/ssh-core",
        None,
        [],
    )
    assert c["username"] is None  # given by Vault

    r = await client.post(f"{url}/{c['id']}/vault-check", headers=admin_headers)
    assert r.json() == {
        "ok": True,
        "fields": ["enable_secret", "password", "username"],
        "error": None,
    }
    vault.put("secret", "dcm/ssh-core", {"username": "netops"})  # someone broke it
    r = await client.post(f"{url}/{c['id']}/vault-check", headers=admin_headers)
    assert r.json()["ok"] is False and "password or a private key" in r.json()["error"]
    vault.put("secret", "dcm/ssh-core", SSH_SECRET)

    # Rename: still checked against Vault, still nothing stored.
    r = await client.patch(f"{url}/{c['id']}", headers=admin_headers, json={"name": "core"})
    assert r.status_code == 200 and r.json()["name"] == "core"
    r = await client.patch(f"{url}/{c['id']}", headers=admin_headers, json={"password": "p"})
    assert r.status_code == 422

    # Back to the database: then the secrets are required.
    r = await client.patch(f"{url}/{c['id']}", headers=admin_headers, json={"vault_path": None})
    assert r.status_code == 422 and "username is required" in r.text
    r = await client.patch(
        f"{url}/{c['id']}",
        headers=admin_headers,
        json={"vault_path": None, "username": "netops", "password": "local-pass"},
    )
    assert r.status_code == 200, r.text
    assert (r.json()["secret_source"], r.json()["secret_fields"]) == ("database", ["password"])

    # And to Vault again, in another mount: the local secrets are dropped.
    vault.mounts["network"] = (2, {})
    body = {"vault_path": "ssh-core", "vault_mount": "network"}
    r = await client.patch(f"{url}/{c['id']}", headers=admin_headers, json=body)
    assert r.status_code == 422 and "no secret at network/ssh-core" in r.text
    vault.put("network", "ssh-core", SSH_SECRET)
    r = await client.patch(f"{url}/{c['id']}", headers=admin_headers, json=body)
    assert r.status_code == 200, r.text
    assert (r.json()["vault_mount"], r.json()["secret_source"]) == ("network", "vault")
    from sqlalchemy import select

    from app.core.crypto import decrypt_json
    from app.db.session import SessionLocal
    from app.models import Credential

    async with SessionLocal() as db:
        stored = await db.scalar(select(Credential).where(Credential.id == c["id"]))
        assert decrypt_json(stored.secret) == {}


async def test_vault_not_configured(client, admin_headers, monkeypatch):
    monkeypatch.setattr(get_settings(), "vault_addr", None)
    r = await client.post(
        "/api/v1/credentials",
        headers=admin_headers,
        json={"name": "x", "kind": "ssh", "vault_path": "dcm/a"},
    )
    assert r.status_code == 422 and "Vault is not configured" in r.text


async def test_ssh_discovery_with_vault(
    client, admin_headers, vault, ssh_sim, queued_runs, monkeypatch
):
    vault.put("secret", "dcm/ios", SSH_SECRET)
    cid = await _credential(
        client, admin_headers, {"name": "ios-vault", "kind": "ssh", "vault_path": "dcm/ios"}
    )
    device = await _device(
        client,
        admin_headers,
        hostname="lab-sw-02",
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_ios"],
        ssh_platform="cisco_ios",
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result == {"status": "success", "error": None, "plugin": "ssh_cisco_ios"}

    # The password was rotated in Vault but not on the device: the login fails...
    vault.put("secret", "dcm/ios", {**SSH_SECRET, "password": "rotated-pass"})
    vault_client.reset()  # the cache would hide the change for VAULT_CACHE_SECONDS
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed" and "Authentication" in result["error"]

    # ...and when Vault is down, the error says so (nothing else is tried).
    monkeypatch.setattr(get_settings(), "vault_addr", "http://127.0.0.1:1")
    vault_client.reset()
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed"
    assert result["error"].startswith("SSH: Vault: Vault unreachable"), result


async def test_api_discovery_and_readiness_with_vault(client, admin_headers, vault, ontap_sim):
    from tests import ontapsim

    vault.put("secret", "storage/ontap", {"username": ontapsim.USERNAME, "password": "x"})
    r = await client.post(
        "/api/v1/credentials",
        headers=admin_headers,
        json={"name": "ontap-vault", "kind": "api", "vault_path": "storage/ontap"},
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    device_id = await _array(client, admin_headers, ontap_sim, discover=False, cid=cid)

    secret = {"username": ontapsim.USERNAME, "password": ontapsim.PASSWORD}
    vault.put("secret", "storage/ontap", secret)
    vault_client.reset()
    from tests.test_storage import _discover_now

    run = await _discover_now(device_id)
    assert run.status == "success", run.error
    r = await client.post(f"/api/v1/storage/systems/{device_id}/readiness", headers=admin_headers)
    assert r.status_code == 200, r.text

    vault.put("secret", "storage/ontap", {"username": "admin"})  # password gone
    vault_client.reset()
    r = await client.post(f"/api/v1/storage/systems/{device_id}/readiness", headers=admin_headers)
    assert r.status_code == 502 and "Vault" in r.json()["detail"]
    assert "password are required" in r.json()["detail"]


async def test_jobs_report_vault_problems(vault, monkeypatch):
    from app.models import Credential, CredentialKind
    from app.vault.credentials import unusable

    credential = Credential(name="c", kind=CredentialKind.SSH, vault_path="dcm/none")
    credential.secrets = {}
    assert await unusable(None, credential, "SSH") == "the device was deleted"
    assert await unusable(object(), None, "SSH") == "no SSH credential"
    assert (await unusable(object(), credential, "SSH")).startswith("Vault: no secret at")
    vault.put("secret", "dcm/none", SSH_SECRET)
    assert await unusable(object(), credential, "SSH") is None
    assert credential.secrets["password"] == sshsim.SSH_PASSWORD
    with pytest.raises(RuntimeError, match="not read yet"):
        _ = Credential(name="d", kind=CredentialKind.SSH, vault_path="x").secrets


def test_settings_from_env(monkeypatch):
    """Values from .env are text: the example file must load as it is."""
    from pathlib import Path

    from app.core.config import Settings

    example = Path(__file__).resolve().parents[2] / ".env.example"
    for line in example.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    settings = Settings()
    assert settings.vault_kv_version == 2 and not settings.vault_addr
    monkeypatch.setenv("VAULT_KV_VERSION", "3")
    with pytest.raises(ValueError):
        Settings()
