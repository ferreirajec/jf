"""The "Test connection" button: SNMP, SSH and API checked step by step, nothing stored."""

import pytest
from sqlalchemy import update

from app.db.session import SessionLocal
from app.models import Device
from tests import hpesim, morpheussim, ontapsim, simplivitysim, sshsim
from tests.conftest import login
from tests.test_discovery import _credential, _device
from tests.test_hostkeys import OTHER_KEY
from tests.test_ssh import SSH_PASSWORD_CRED


async def _check(client, headers, device_id: int) -> dict[str, dict]:
    r = await client.post(f"/api/v1/devices/{device_id}/test-connection", headers=headers)
    assert r.status_code == 200, r.text
    return {m["method"]: m for m in r.json()}


def _steps(result: dict) -> list[tuple[str, bool]]:
    return [(s["name"], s["ok"]) for s in result["steps"]]


async def test_needs_a_credential(client, admin_headers):
    device = await _device(client, admin_headers)
    r = await client.post(f"/api/v1/devices/{device['id']}/test-connection", headers=admin_headers)
    assert r.status_code == 400 and "credential" in r.json()["detail"]


async def test_viewer_cannot_test(client, admin_headers):
    await client.post(
        "/api/v1/auth/users",
        headers=admin_headers,
        json={"username": "viewer1", "password": "Blue-heron-4417", "role": "viewer"},
    )
    viewer = await login(client, "viewer1", "Blue-heron-4417")
    r = await client.post("/api/v1/devices/1/test-connection", headers=viewer)
    assert r.status_code == 403


async def test_snmp(client, admin_headers, snmp_agent):
    good = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": "cisco-switch"}
    )
    device = await _device(client, admin_headers, credential_id=good, snmp_port=snmp_agent)
    snmp = (await _check(client, admin_headers, device["id"]))["snmp"]
    assert snmp["ok"] and snmp["credential"] == "v2c"
    assert snmp["target"] == f"127.0.0.1:{snmp_agent}"
    assert "sysName lab-sw-01.example.net" in snmp["steps"][0]["detail"]

    # A wrong community gets no answer at all with v2c: the message says so.
    bad = await _credential(
        client, admin_headers, {"name": "v2c-bad", "kind": "snmp-v2c", "community": "nope"}
    )
    await client.patch(
        f"/api/v1/devices/{device['id']}", headers=admin_headers, json={"credential_id": bad}
    )
    snmp = (await _check(client, admin_headers, device["id"]))["snmp"]
    assert not snmp["ok"]
    assert "wrong community" in snmp["steps"][0]["detail"], snmp

    # Nothing was stored: the device was never discovered.
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert d["status"] == "unknown" and d["last_discovered_at"] is None
    runs = await client.get(f"/api/v1/devices/{device['id']}/discovery-runs", headers=admin_headers)
    assert runs.json() == []


async def test_ssh_login_and_enable(client, admin_headers, ssh_sim):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_ios"],
        ssh_platform="cisco_ios",
    )
    ssh = (await _check(client, admin_headers, device["id"]))["ssh"]
    assert ssh["ok"], ssh
    assert _steps(ssh) == [
        ("TCP port", True),
        ("SSH handshake", True),
        ("Host key", True),
        ("Login", True),
        ("Enable mode", True),
    ]
    assert "SHA256:" in ssh["steps"][1]["detail"]
    assert "not stored yet" in ssh["steps"][2]["detail"]
    assert ssh["steps"][4]["detail"].endswith("#")
    # The test does not learn the host key: only a discovery does.
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert d["ssh_host_key"] is None


async def test_ssh_without_platform(client, admin_headers, ssh_sim):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client, admin_headers, ssh_credential_id=cid, ssh_port=ssh_sim["ports"]["cisco_nxos"]
    )
    ssh = (await _check(client, admin_headers, device["id"]))["ssh"]
    assert ssh["ok"], ssh["steps"]
    assert "platform not set" in ssh["steps"][-1]["detail"]


async def test_ssh_wrong_password(client, admin_headers, ssh_sim):
    cid = await _credential(
        client,
        admin_headers,
        {"name": "bad", "kind": "ssh", "username": sshsim.SSH_USER, "password": "wrong"},
    )
    device = await _device(
        client,
        admin_headers,
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_nxos"],
        ssh_platform="cisco_nxos",
    )
    ssh = (await _check(client, admin_headers, device["id"]))["ssh"]
    assert not ssh["ok"]
    assert _steps(ssh)[-1] == ("Login", False)
    assert "authentication failed" in ssh["steps"][-1]["detail"]


async def test_ssh_host_key_changed(client, admin_headers, ssh_sim):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["arista_eos"],
        ssh_platform="arista_eos",
    )
    async with SessionLocal() as db:
        await db.execute(
            update(Device).where(Device.id == device["id"]).values(ssh_host_key=OTHER_KEY)
        )
        await db.commit()
    ssh = (await _check(client, admin_headers, device["id"]))["ssh"]
    assert not ssh["ok"]
    assert _steps(ssh)[-1] == ("Host key", False)  # no login attempted
    assert "does not match" in ssh["steps"][-1]["detail"]


async def test_ssh_port_closed_and_not_ssh(client, admin_headers, ontap_sim):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(client, admin_headers, ssh_credential_id=cid, ssh_port=9)
    ssh = (await _check(client, admin_headers, device["id"]))["ssh"]
    assert _steps(ssh) == [("TCP port", False)]
    assert "cannot connect to 127.0.0.1:9" in ssh["steps"][0]["detail"]

    # Something listens, but it does not speak SSH: the handshake fails.
    await client.patch(
        f"/api/v1/devices/{device['id']}",
        headers=admin_headers,
        json={"ssh_port": ontap_sim.port},
    )
    ssh = (await _check(client, admin_headers, device["id"]))["ssh"]
    assert _steps(ssh) == [("TCP port", True), ("SSH handshake", False)]


API_SIMS = {
    "netapp_ontap": ("ontap_sim", ontapsim, "cluster "),
    "hpe_nimble": ("nimble_sim", hpesim, "NimbleOS"),
    "hpe_alletra": ("wsapi_sim", hpesim, "HPE "),
    "hpe_morpheus": ("morpheus_sim", morpheussim, "logged in"),
    "hpe_simplivity": ("simplivity_sim", simplivitysim, "logged in, OmniStack"),
}


@pytest.mark.parametrize("platform", list(API_SIMS))
async def test_api(client, admin_headers, request, platform):
    fixture, module, expected = API_SIMS[platform]
    sim = request.getfixturevalue(fixture)
    good = await _credential(
        client,
        admin_headers,
        {"name": "api", "kind": "api", "username": module.USERNAME, "password": module.PASSWORD},
    )
    device = await _device(
        client,
        admin_headers,
        api_credential_id=good,
        api_port=sim.port,
        api_platform=platform,
        api_verify_tls=False,
    )
    api = (await _check(client, admin_headers, device["id"]))["api"]
    assert api["ok"], api
    assert _steps(api) == [("TCP port", True), ("Login", True)]
    assert expected in api["steps"][1]["detail"]

    bad = await _credential(
        client,
        admin_headers,
        {"name": "api-bad", "kind": "api", "username": module.USERNAME, "password": "wrong"},
    )
    await client.patch(
        f"/api/v1/devices/{device['id']}", headers=admin_headers, json={"api_credential_id": bad}
    )
    api = (await _check(client, admin_headers, device["id"]))["api"]
    assert _steps(api) == [("TCP port", True), ("Login", False)], api


async def test_api_tls_verification(client, admin_headers, ontap_sim):
    cid = await _credential(
        client,
        admin_headers,
        {"name": "api", "kind": "api", "username": ontapsim.USERNAME, "password": "x"},
    )
    device = await _device(
        client, admin_headers, api_credential_id=cid, api_port=ontap_sim.port, api_verify_tls=True
    )
    api = (await _check(client, admin_headers, device["id"]))["api"]
    assert _steps(api) == [("TCP port", True), ("Login", False)]
    assert "CERTIFICATE_VERIFY_FAILED" in api["steps"][1]["detail"], api


async def test_vcenter(client, admin_headers, vcsim_server):
    from tests import vcsim

    cid = await _credential(
        client,
        admin_headers,
        {"name": "vc", "kind": "api", "username": vcsim.USERNAME, "password": vcsim.PASSWORD},
    )
    device = await _device(
        client,
        admin_headers,
        api_credential_id=cid,
        api_port=vcsim_server.port,
        api_platform="vmware_vcenter",
        api_verify_tls=False,
    )
    api = (await _check(client, admin_headers, device["id"]))["api"]
    assert api["ok"], api
    assert "VMware vCenter Server" in api["steps"][1]["detail"]

    bad = await _credential(
        client,
        admin_headers,
        {"name": "vc-bad", "kind": "api", "username": vcsim.USERNAME, "password": "wrong"},
    )
    await client.patch(
        f"/api/v1/devices/{device['id']}", headers=admin_headers, json={"api_credential_id": bad}
    )
    api = (await _check(client, admin_headers, device["id"]))["api"]
    assert not api["ok"]
    assert "incorrect user name or password" in api["steps"][-1]["detail"]


async def test_hyperv(client, admin_headers, winrm_server):
    from tests import winrmsim

    cid = await _credential(
        client,
        admin_headers,
        {
            "name": "hv",
            "kind": "api",
            "username": f"{winrmsim.DOMAIN}\\{winrmsim.USERNAME}",
            "password": winrmsim.PASSWORD,
        },
    )
    device = await _device(
        client,
        admin_headers,
        management_ip="127.0.0.3",
        api_credential_id=cid,
        api_port=winrm_server.port,
        api_platform="microsoft_hyperv",
        api_verify_tls=False,
    )
    api = (await _check(client, admin_headers, device["id"]))["api"]
    assert api["ok"], api
    assert "WinRM shell opened" in api["steps"][1]["detail"]


async def test_all_methods_at_once(client, admin_headers, snmp_agent, ssh_sim, ontap_sim):
    snmp = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": "cisco-switch"}
    )
    ssh = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    api = await _credential(
        client,
        admin_headers,
        {"name": "api", "kind": "api", "username": ontapsim.USERNAME, "password": "wrong"},
    )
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
        api_verify_tls=False,
    )
    r = await client.post(f"/api/v1/devices/{device['id']}/test-connection", headers=admin_headers)
    assert [(m["method"], m["ok"]) for m in r.json()] == [
        ("snmp", True),
        ("ssh", True),
        ("api", False),
    ]
    assert "refused the login" in r.json()[2]["steps"][-1]["detail"]
