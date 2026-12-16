"""Connection test (SNMP, SSH, API) and legacy SSH algorithms."""

import asyncio
import socket

import pytest

from app.compute.drivers import driver_for as compute_driver
from app.db.session import SessionLocal
from app.discovery.conntest import algorithm_check, read_offer
from app.discovery.hostkeys import disabled_algorithms
from app.models import DiscoveryRun
from app.storage.drivers import driver_for as storage_driver
from tests import hpesim, morpheussim, simplivitysim, sshsim, vcsim, winrmsim
from tests.test_discovery import SIM, _credential, _device, _discover
from tests.test_ssh import SSH_PASSWORD_CRED
from tests.test_storage import API_CRED


async def _test(client, headers, device_id, **body) -> dict:
    r = await client.post(
        f"/api/v1/devices/{device_id}/connection-test", headers=headers, json=body
    )
    assert r.status_code == 200, r.text
    return r.json()


def _by(result: dict) -> dict:
    return {r["protocol"]: r for r in result["results"]}


def _free_tcp_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def legacy_switch():
    device, port, server = await sshsim.start_legacy()
    yield port
    server.close()


async def test_all_protocols_pass_and_nothing_is_stored(
    client, admin_headers, snmp_agent, ssh_sim, ontap_sim
):
    snmp = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": SIM}
    )
    ssh = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    api = await _credential(client, admin_headers, API_CRED)
    device = await _device(
        client,
        admin_headers,
        credential_id=snmp,
        snmp_port=snmp_agent,
        ssh_credential_id=ssh,
        ssh_port=ssh_sim["ports"]["cisco_ios"],
        ssh_platform="cisco_ios",
        api_credential_id=api,
        api_port=ontap_sim.port,
        api_platform="netapp_ontap",
        api_verify_tls=False,
    )
    result = await _test(client, admin_headers, device["id"])
    assert result["ok"], result
    by = _by(result)
    assert set(by) == {"snmp", "ssh", "api"}
    assert "lab-sw" in by["snmp"]["steps"][0]["detail"]

    steps = {s["name"]: s for s in by["ssh"]["steps"]}
    assert list(steps) == [
        "TCP connection",
        "SSH banner and algorithms",
        "Host key",
        "Login",
        "Enable mode",
    ]
    assert not steps["SSH banner and algorithms"]["warning"]
    assert "not stored yet" in steps["Host key"]["detail"] and steps["Host key"]["warning"]
    assert "logged in as" in steps["Login"]["detail"]
    assert "ONTAP" in by["api"]["steps"][-1]["detail"]

    # A test changes nothing: no host key learned, no discovery run.
    r = await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)
    assert r.json()["ssh_host_key"] is None
    async with SessionLocal() as db:
        assert await db.get(DiscoveryRun, 1) is None


async def test_failures_carry_a_hint(client, admin_headers, snmp_agent, ssh_sim, ontap_sim):
    snmp = await _credential(
        client, admin_headers, {"name": "bad-v2c", "kind": "snmp-v2c", "community": "nope"}
    )
    ssh = await _credential(client, admin_headers, {**SSH_PASSWORD_CRED, "password": "wrong"})
    api = await _credential(client, admin_headers, {**API_CRED, "password": "wrong"})
    device = await _device(
        client,
        admin_headers,
        credential_id=snmp,
        snmp_port=snmp_agent,
        ssh_credential_id=ssh,
        ssh_port=ssh_sim["ports"]["cisco_ios"],
        api_credential_id=api,
        api_port=ontap_sim.port,
        api_platform="netapp_ontap",
        api_verify_tls=False,
    )
    result = await _test(client, admin_headers, device["id"])
    assert not result["ok"]
    by = _by(result)
    assert not by["snmp"]["ok"] and "UDP" in by["snmp"]["hint"]
    assert not by["ssh"]["ok"] and by["ssh"]["steps"][-1]["name"] == "Login"
    assert "refused user" in by["ssh"]["steps"][-1]["detail"]
    assert "user name and password" in by["ssh"]["hint"]
    assert not by["api"]["ok"] and "credential" in by["api"]["hint"]

    # The form's settings, before they are saved: a closed port, the API left out.
    closed = _free_tcp_port()
    result = await _test(
        client,
        admin_headers,
        device["id"],
        credential_id=None,
        ssh_port=closed,
        api_credential_id=None,
    )
    by = _by(result)
    assert set(by) == {"ssh"}
    assert by["ssh"]["steps"] == [
        {
            "name": "TCP connection",
            "ok": False,
            "detail": f"127.0.0.1:{closed} refused the connection",
            "warning": False,
        }
    ]

    # Every credential left out: nothing to test.
    r = await client.post(
        f"/api/v1/devices/{device['id']}/connection-test",
        headers=admin_headers,
        json={"credential_id": None, "ssh_credential_id": None, "api_credential_id": None},
    )
    assert r.status_code == 400
    # A credential of the wrong kind is refused, as when saving.
    r = await client.post(
        f"/api/v1/devices/{device['id']}/connection-test",
        headers=admin_headers,
        json={"ssh_credential_id": api},
    )
    assert r.status_code == 422


async def test_viewer_cannot_test(client, admin_headers):
    r = await client.post(
        "/api/v1/auth/users",
        headers=admin_headers,
        json={"username": "viewer1", "password": "Blue-heron-4417", "role": "viewer"},
    )
    assert r.status_code == 201
    from tests.conftest import login

    viewer = await login(client, "viewer1", "Blue-heron-4417")
    device = await _device(client, admin_headers)
    r = await client.post(f"/api/v1/devices/{device['id']}/connection-test", headers=viewer)
    assert r.status_code == 403


def test_disabled_algorithms():
    assert disabled_algorithms(True) == {}
    off = disabled_algorithms(False)
    assert "diffie-hellman-group1-sha1" in off["kex"] and off["keys"] == ["ssh-rsa"]


async def test_legacy_switch(client, admin_headers, legacy_switch, queued_runs):
    offer = await asyncio.to_thread(read_offer, "127.0.0.1", legacy_switch, 5)
    assert offer.banner.startswith("SSH-2.0-")
    assert set(offer.kex) >= set(sshsim.LEGACY_KEX) and offer.host_keys == ["ssh-rsa"]
    ok, detail, _, hint = algorithm_check(offer, legacy=False)
    assert not ok and "Allow legacy SSH algorithms" in hint

    ssh = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="old-sw-01",
        ssh_credential_id=ssh,
        ssh_port=legacy_switch,
        ssh_platform="cisco_ios",
    )
    assert device["ssh_legacy_algorithms"] is False

    # Off: the test says why, and so does a discovery (no "internal error").
    by = _by(await _test(client, admin_headers, device["id"]))
    step = by["ssh"]["steps"][-1]
    assert step["name"] == "SSH banner and algorithms" and not step["ok"]
    assert "only offers legacy algorithms" in step["detail"]
    assert "Allow legacy SSH algorithms" in by["ssh"]["hint"]
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed"
    assert "internal error" not in result["error"]
    assert "Allow legacy SSH algorithms" in result["error"]

    # Tried from the form with the option on: passes, with a warning.
    result = await _test(client, admin_headers, device["id"], ssh_legacy_algorithms=True)
    assert result["ok"], result
    algorithms = _by(result)["ssh"]["steps"][1]
    assert algorithms["warning"] and "legacy" in algorithms["detail"]
    assert "diffie-hellman-group14-sha1" in algorithms["detail"]

    # Saved on the device: discovery works and learns the RSA host key.
    r = await client.patch(
        f"/api/v1/devices/{device['id']}",
        headers=admin_headers,
        json={"ssh_legacy_algorithms": True},
    )
    assert r.json()["ssh_legacy_algorithms"] is True
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "success", result
    r = await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)
    assert r.json()["ssh_host_key"].startswith("ssh-rsa ")
    by = _by(await _test(client, admin_headers, device["id"]))
    assert "matches the stored key" in by["ssh"]["steps"][2]["detail"]


async def test_driver_probes(nimble_sim, wsapi_sim, morpheus_sim, simplivity_sim, winrm_server):
    async with storage_driver(
        "hpe_nimble", "127.0.0.1", nimble_sim.port, hpesim.USERNAME, hpesim.PASSWORD, False
    ) as d:
        assert "NimbleOS" in await d.probe()
    async with storage_driver(
        "hpe_alletra", "127.0.0.1", wsapi_sim.port, hpesim.USERNAME, hpesim.PASSWORD, False
    ) as d:
        assert "HPE" in await d.probe()
    async with compute_driver(
        "hpe_morpheus",
        "127.0.0.1",
        morpheus_sim.port,
        morpheussim.USERNAME,
        morpheussim.PASSWORD,
        False,
    ) as d:
        assert (await d.probe()).startswith("HPE Morpheus")
    async with compute_driver(
        "hpe_simplivity",
        "127.0.0.1",
        simplivity_sim.port,
        simplivitysim.USERNAME,
        simplivitysim.PASSWORD,
        False,
    ) as d:
        assert "OmniStack" in await d.probe()
    async with compute_driver(
        "microsoft_hyperv",
        "127.0.0.2",
        winrm_server.port,
        f"{winrmsim.DOMAIN}\\{winrmsim.USERNAME}",
        winrmsim.PASSWORD,
        False,
    ) as d:
        assert (await d.probe()).startswith("PowerShell on ")


async def test_vcenter_probe(vcsim_server):
    async with compute_driver(
        "vmware_vcenter",
        "127.0.0.1",
        vcsim_server.port,
        vcsim.USERNAME,
        vcsim.PASSWORD,
        False,
    ) as d:
        assert "VMware" in await d.probe()


async def test_unexpected_errors_never_escape(client, admin_headers, monkeypatch):
    from app.discovery import conntest

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(conntest, "test_ssh", boom)
    ssh = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(client, admin_headers, ssh_credential_id=ssh)
    by = _by(await _test(client, admin_headers, device["id"]))
    assert by["ssh"]["steps"] == [
        {"name": "Test", "ok": False, "detail": "RuntimeError: kaboom", "warning": False}
    ]
