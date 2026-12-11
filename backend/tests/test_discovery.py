from app.db.session import SessionLocal
from app.discovery.service import run_discovery
from tests.conftest import SNMP_V3, login

SIM = "cisco-switch"  # community (v2c) and context name (v3) of the simulated switch


async def _credential(client, headers, body) -> int:
    r = await client.post("/api/v1/credentials", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _device(client, headers, **extra) -> dict:
    body = {
        "hostname": "lab-sw-01",
        "management_ip": "127.0.0.1",
        "vendor": "unknown",
        "device_type": "switch",
        **extra,
    }
    r = await client.post("/api/v1/devices", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _discover(client, headers, device_id, queued_runs) -> dict:
    r = await client.post(f"/api/v1/devices/{device_id}/discover", headers=headers)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending"
    assert queued_runs[-1] == r.json()["id"]
    async with SessionLocal() as db:
        run = await run_discovery(db, queued_runs[-1])
    return {"status": run.status, "error": run.error, "plugin": run.plugin}


async def _assert_discovered(client, headers, device_id):
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=headers)).json()
    assert d["status"] == "online"
    assert d["vendor"] == "Cisco"
    assert d["model"] == "WS-C3750X-48P-S"
    assert d["serial_number"] == "FOC1234X0AB"
    assert d["firmware_version"] == "15.2(4)E10"
    assert d["sys_name"] == "lab-sw-01.example.net"
    assert d["sys_location"] == "LIS1 Rack A12"
    assert d["uptime_seconds"] == 1234567
    assert d["discovery_plugin"] == "cisco"
    assert d["last_discovered_at"] and d["last_discovery_error"] is None
    assert d["hostname"] == "lab-sw-01"  # the name given by the user is kept


async def test_discovery_snmp_v2c(client, admin_headers, snmp_agent, queued_runs):
    cid = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": SIM}
    )
    core = await _device(client, admin_headers, hostname="core-sw-01", management_ip="10.0.0.2")
    device = await _device(client, admin_headers, credential_id=cid, snmp_port=snmp_agent)

    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result == {"status": "success", "error": None, "plugin": "cisco"}
    await _assert_discovered(client, admin_headers, device["id"])

    neighbors = (
        await client.get(f"/api/v1/devices/{device['id']}/neighbors", headers=admin_headers)
    ).json()
    assert [
        (
            n["protocol"],
            n["local_port"],
            n["remote_system_name"],
            n["remote_port"],
            n["remote_device_id"],
        )
        for n in neighbors
    ] == [
        ("cdp", "Gi1/0/1", "access-sw-07.example.net", "GigabitEthernet1/0/52", None),
        ("lldp", "Gi1/0/49", "core-sw-01", "Ethernet49/1", core["id"]),
        ("lldp", "Gi1/0/50", "core-sw-02", "00:1c:73:00:bb:31", None),
        # No ifName for this port: the local name comes from ifDescr; the NX-OS
        # "name(serial)" CDP id is cleaned up.
        ("cdp", "GigabitEthernet1/0/2", "lab-nx-01", "Ethernet1/2", None),
    ]
    by_port = {n["local_port"]: n for n in neighbors}
    assert by_port["Gi1/0/49"]["remote_management_ip"] == "10.0.0.2"
    assert by_port["Gi1/0/49"]["remote_chassis_id"] == "00:1c:73:00:aa:01"
    assert by_port["Gi1/0/1"]["remote_management_ip"] == "10.0.1.7"
    assert by_port["Gi1/0/1"]["remote_platform"] == "cisco WS-C2960X-48FPD-L"

    runs = (
        await client.get(f"/api/v1/devices/{device['id']}/discovery-runs", headers=admin_headers)
    ).json()
    assert [r["status"] for r in runs] == ["success"]

    # Rediscovery replaces the neighbour list instead of appending to it.
    await _discover(client, admin_headers, device["id"], queued_runs)
    neighbors = (
        await client.get(f"/api/v1/devices/{device['id']}/neighbors", headers=admin_headers)
    ).json()
    assert len(neighbors) == 4


async def test_discovery_snmp_v3_auth_priv(client, admin_headers, snmp_agent, queued_runs):
    cid = await _credential(
        client,
        admin_headers,
        {
            "name": "v3",
            "kind": "snmp-v3",
            "username": SNMP_V3["username"],
            "auth_protocol": SNMP_V3["auth_protocol"],
            "auth_password": SNMP_V3["auth_password"],
            "priv_protocol": SNMP_V3["priv_protocol"],
            "priv_password": SNMP_V3["priv_password"],
            "context_name": SIM,
        },
    )
    device = await _device(client, admin_headers, credential_id=cid, snmp_port=snmp_agent)
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "success", result
    await _assert_discovered(client, admin_headers, device["id"])


async def test_wrong_v3_password_fails_cleanly(client, admin_headers, snmp_agent, queued_runs):
    cid = await _credential(
        client,
        admin_headers,
        {
            "name": "v3-bad",
            "kind": "snmp-v3",
            "username": SNMP_V3["username"],
            "auth_protocol": "SHA",
            "auth_password": "wrong-password",
            "priv_protocol": "AES",
            "priv_password": SNMP_V3["priv_password"],
            "context_name": SIM,
        },
    )
    device = await _device(client, admin_headers, credential_id=cid, snmp_port=snmp_agent)
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed"
    assert "digest" in result["error"].lower()
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert d["status"] == "unreachable"
    assert d["last_discovery_error"] == result["error"]


async def test_wrong_community_times_out(client, admin_headers, snmp_agent, queued_runs):
    cid = await _credential(
        client, admin_headers, {"name": "bad", "kind": "snmp-v2c", "community": "nope"}
    )
    device = await _device(client, admin_headers, credential_id=cid, snmp_port=snmp_agent)
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed"
    assert "timeout" in result["error"].lower()


async def test_discover_requires_credential(client, admin_headers, queued_runs):
    device = await _device(client, admin_headers)
    r = await client.post(f"/api/v1/devices/{device['id']}/discover", headers=admin_headers)
    assert r.status_code == 400
    assert queued_runs == []


async def test_active_run_is_reused(client, admin_headers, queued_runs):
    cid = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": SIM}
    )
    device = await _device(client, admin_headers, credential_id=cid)
    first = await client.post(f"/api/v1/devices/{device['id']}/discover", headers=admin_headers)
    second = await client.post(f"/api/v1/devices/{device['id']}/discover", headers=admin_headers)
    assert first.json()["id"] == second.json()["id"]
    assert len(queued_runs) == 1


async def test_queue_down_returns_503(client, admin_headers, monkeypatch):
    from app.discovery import queue

    def broken(_run_id):
        raise ConnectionError("redis down")

    monkeypatch.setattr(queue, "enqueue_discovery", broken)
    cid = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": SIM}
    )
    device = await _device(client, admin_headers, credential_id=cid)
    r = await client.post(f"/api/v1/devices/{device['id']}/discover", headers=admin_headers)
    assert r.status_code == 503
    runs = (
        await client.get(f"/api/v1/devices/{device['id']}/discovery-runs", headers=admin_headers)
    ).json()
    assert runs[0]["status"] == "failed"


async def test_discover_all_and_permissions(client, admin_headers, queued_runs):
    cid = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": SIM}
    )
    await _device(client, admin_headers, credential_id=cid)
    await _device(client, admin_headers, hostname="no-cred", management_ip="10.9.9.9")
    r = await client.post("/api/v1/devices/discover-all", headers=admin_headers)
    assert r.status_code == 202 and r.json() == {"queued": 1}

    await client.post(
        "/api/v1/auth/users",
        headers=admin_headers,
        json={"username": "viewer1", "password": "viewer-password-1", "role": "viewer"},
    )
    viewer = await login(client, "viewer1", "viewer-password-1")
    assert (await client.post("/api/v1/devices/discover-all", headers=viewer)).status_code == 403


async def test_plugins_endpoint(client, admin_headers):
    r = await client.get("/api/v1/plugins", headers=admin_headers)
    names = {p["name"] for p in r.json()}
    assert {"generic_snmp", "cisco", "arista", "juniper", "brocade"} <= names
