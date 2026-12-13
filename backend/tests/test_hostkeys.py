import asyncio
import os

import asyncssh
import pytest
from sqlalchemy import update

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.discovery import hostkeys
from app.discovery.hostkeys import HostKey, HostKeyError, fingerprint, pinned, verify
from app.discovery.ssh import SshAuth, SshError, _collect, _params, collect
from app.jobs.upgrade import ImageSpec, Options, Progress, UpgradeError, upgrade
from app.models import Device
from tests import sshsim
from tests.test_discovery import _credential, _device, _discover
from tests.test_ssh import SSH_PASSWORD_CRED

OTHER_KEY = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().strip()
AUTH = SshAuth(sshsim.SSH_USER, sshsim.SSH_PASSWORD, enable_secret=sshsim.ENABLE_SECRET)


def test_fingerprint():
    line = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
    assert fingerprint(line).startswith("SHA256:")
    assert "=" not in fingerprint(line)
    assert fingerprint(None) is None
    assert fingerprint("garbage") is None


async def test_verify_policies(ssh_sim):
    port = ssh_sim["ports"]["cisco_ios"]
    seen = await asyncio.to_thread(hostkeys.fetch, "127.0.0.1", port, 5)
    assert seen.startswith("ssh-ed25519 ")

    key = HostKey()
    await asyncio.to_thread(verify, "127.0.0.1", port, key, 5, "tofu")
    assert (key.seen, key.new) == (seen, True)

    key = HostKey(expected=seen)
    await asyncio.to_thread(verify, "127.0.0.1", port, key, 5, "strict")
    assert (key.seen, key.new) == (seen, False)

    with pytest.raises(HostKeyError, match="policy strict"):
        await asyncio.to_thread(verify, "127.0.0.1", port, HostKey(), 5, "strict")
    with pytest.raises(HostKeyError, match="host key changed") as err:
        await asyncio.to_thread(verify, "127.0.0.1", port, HostKey(expected=OTHER_KEY), 5, "tofu")
    assert fingerprint(OTHER_KEY) in str(err.value) and fingerprint(seen) in str(err.value)

    key = HostKey(expected=OTHER_KEY)
    await asyncio.to_thread(verify, "127.0.0.1", port, key, 5, "off")
    assert key.seen is None  # nothing fetched, nothing checked


async def test_pinned_login_refuses_another_key(ssh_sim):
    """The login itself only accepts the verified key: a second connection answered by
    another server (here: the right port, but a pin to another key) is refused."""
    port = ssh_sim["ports"]["cisco_ios"]
    key = HostKey(seen=OTHER_KEY)
    with pinned("127.0.0.1", port, key) as extra:
        assert extra["ssh_strict"] and not extra["system_host_keys"]
        path = extra["alt_key_file"]
        with pytest.raises(SshError, match="not found in known_hosts|SSHException"):
            params = _params("127.0.0.1", port, AUTH, 5, extra)
            await asyncio.to_thread(_collect, params, AUTH, "cisco_ios", 5)
    assert not os.path.exists(path)

    platform, outputs = await asyncio.to_thread(
        collect, "127.0.0.1", port, AUTH, "cisco_ios", 10, HostKey()
    )
    assert platform == "cisco_ios" and outputs


async def test_discovery_learns_and_checks_the_key(client, admin_headers, ssh_sim, queued_runs):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    port = ssh_sim["ports"]["cisco_ios"]
    device = await _device(
        client,
        admin_headers,
        hostname="lab-sw-02",
        ssh_credential_id=cid,
        ssh_port=port,
        ssh_platform="cisco_ios",
    )
    assert device["ssh_host_key"] is None and device["ssh_host_key_fingerprint"] is None
    url = f"/api/v1/devices/{device['id']}"

    # First use: learned and stored.
    assert (await _discover(client, admin_headers, device["id"], queued_runs))["status"] == (
        "success"
    )
    d = (await client.get(url, headers=admin_headers)).json()
    seen = await asyncio.to_thread(hostkeys.fetch, "127.0.0.1", port, 5)
    assert d["ssh_host_key"] == seen
    assert d["ssh_host_key_fingerprint"] == fingerprint(seen)
    assert d["ssh_host_key_seen_at"]

    # Same key: fine again.
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "success"

    # The device presents another key than the stored one: refused, nothing sent.
    async with SessionLocal() as db:
        await db.execute(
            update(Device).where(Device.id == device["id"]).values(ssh_host_key=OTHER_KEY)
        )
        await db.commit()
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed"
    assert "SSH host key changed" in result["error"], result
    d = (await client.get(url, headers=admin_headers)).json()
    assert d["ssh_host_key"] == OTHER_KEY  # not overwritten

    # Forgotten (audited), then learned again.
    r = await client.delete(f"{url}/ssh-host-key", headers=admin_headers)
    assert r.status_code == 200, r.text
    assert r.json()["ssh_host_key"] is None and r.json()["ssh_host_key_seen_at"] is None
    events = (
        await client.get(
            "/api/v1/audit", params={"action": "forget_ssh_host_key"}, headers=admin_headers
        )
    ).json()
    assert events["total"] == 1
    assert events["items"][0]["target_name"] == "lab-sw-02"

    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "success"
    d = (await client.get(url, headers=admin_headers)).json()
    assert d["ssh_host_key"] == seen

    # Another address or port is another server: the key is learned again.
    r = await client.patch(url, headers=admin_headers, json={"ssh_port": port})
    assert r.json()["ssh_host_key"] == seen  # unchanged value: kept
    r = await client.patch(url, headers=admin_headers, json={"management_ip": "127.0.0.2"})
    assert r.json()["ssh_host_key"] is None


async def test_strict_policy(client, admin_headers, ssh_sim, queued_runs, monkeypatch):
    monkeypatch.setattr(get_settings(), "ssh_host_key_policy", "strict")
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_nxos"],
        ssh_platform="cisco_nxos",
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed"
    assert "no SSH host key stored" in result["error"] and "SHA256:" in result["error"]
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert d["ssh_host_key"] is None


async def test_upgrade_checks_the_key(ssh_sim):
    port = ssh_sim["ports"]["cisco_ios"]
    image = ImageSpec(version="99.1", filename="x.bin", source_url="http://files/x.bin")
    with pytest.raises(UpgradeError, match="SSH host key changed"):
        await asyncio.to_thread(
            upgrade, "127.0.0.1", port, AUTH, "cisco_ios", image, Options(), Progress(), OTHER_KEY
        )
    # With the right key the upgrade goes through its pre-checks (a dry run).
    seen = await asyncio.to_thread(hostkeys.fetch, "127.0.0.1", port, 5)
    outcome = await asyncio.to_thread(
        upgrade,
        "127.0.0.1",
        port,
        AUTH,
        "cisco_ios",
        image,
        Options(dry_run=True),
        Progress(),
        seen,
    )
    assert outcome.status != "failed"
