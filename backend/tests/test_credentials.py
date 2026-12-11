from sqlalchemy import text

from app.db.session import engine
from tests.conftest import login

V2C = {"name": "lab-v2c", "kind": "snmp-v2c", "community": "s3cret-community"}
V3 = {
    "name": "lab-v3",
    "kind": "snmp-v3",
    "snmp_username": "dcmuser",
    "auth_protocol": "SHA256",
    "auth_password": "authpass123",
    "priv_protocol": "AES",
    "priv_password": "privpass123",
}


async def test_create_and_list_never_returns_secrets(client, admin_headers):
    for body in (V2C, V3):
        r = await client.post("/api/v1/credentials", headers=admin_headers, json=body)
        assert r.status_code == 201, r.text
    r = await client.get("/api/v1/credentials", headers=admin_headers)
    assert [c["name"] for c in r.json()] == ["lab-v2c", "lab-v3"]
    raw = r.text
    for secret in ("s3cret-community", "authpass123", "privpass123"):
        assert secret not in raw
    v3 = r.json()[1]
    assert (v3["snmp_username"], v3["auth_protocol"], v3["priv_protocol"]) == (
        "dcmuser",
        "SHA256",
        "AES",
    )


async def test_secrets_are_encrypted_at_rest(client, admin_headers):
    await client.post("/api/v1/credentials", headers=admin_headers, json=V2C)
    async with engine.connect() as conn:
        stored = (await conn.execute(text("SELECT secret FROM credentials"))).scalar_one()
    assert "s3cret-community" not in stored


async def test_validation(client, admin_headers):
    bad = [
        {"name": "a", "kind": "snmp-v2c"},
        {"name": "b", "kind": "snmp-v3"},
        {"name": "c", "kind": "snmp-v3", "snmp_username": "u", "auth_protocol": "SHA"},
        {
            "name": "d",
            "kind": "snmp-v3",
            "snmp_username": "u",
            "priv_protocol": "AES",
            "priv_password": "privpass123",
        },
        {**V3, "name": "e", "auth_password": "short"},
        {**V3, "name": "f", "auth_protocol": "SHA1"},
    ]
    for body in bad:
        r = await client.post("/api/v1/credentials", headers=admin_headers, json=body)
        assert r.status_code == 422, body


async def test_v3_without_auth_is_allowed(client, admin_headers):
    body = {"name": "noauth", "kind": "snmp-v3", "snmp_username": "monitor"}
    r = await client.post("/api/v1/credentials", headers=admin_headers, json=body)
    assert r.status_code == 201


async def test_update_keeps_secrets_unless_given(client, admin_headers):
    r = await client.post("/api/v1/credentials", headers=admin_headers, json=V3)
    cid = r.json()["id"]
    r = await client.patch(
        f"/api/v1/credentials/{cid}", headers=admin_headers, json={"description": "lab"}
    )
    assert r.status_code == 200 and r.json()["description"] == "lab"
    # Turning privacy off is fine; turning auth off while privacy is on is not.
    r = await client.patch(
        f"/api/v1/credentials/{cid}", headers=admin_headers, json={"auth_protocol": None}
    )
    assert r.status_code == 422
    r = await client.patch(
        f"/api/v1/credentials/{cid}", headers=admin_headers, json={"priv_protocol": None}
    )
    assert r.status_code == 200 and r.json()["priv_protocol"] is None


async def test_delete_in_use_is_refused(client, admin_headers):
    cid = (await client.post("/api/v1/credentials", headers=admin_headers, json=V2C)).json()["id"]
    device = {
        "hostname": "sw1",
        "management_ip": "10.0.0.1",
        "vendor": "x",
        "device_type": "switch",
        "credential_id": cid,
    }
    did = (await client.post("/api/v1/devices", headers=admin_headers, json=device)).json()["id"]
    assert (
        await client.delete(f"/api/v1/credentials/{cid}", headers=admin_headers)
    ).status_code == 409
    await client.patch(
        f"/api/v1/devices/{did}", headers=admin_headers, json={"credential_id": None}
    )
    assert (
        await client.delete(f"/api/v1/credentials/{cid}", headers=admin_headers)
    ).status_code == 204


async def test_unknown_credential_on_device(client, admin_headers):
    device = {
        "hostname": "sw1",
        "management_ip": "10.0.0.1",
        "vendor": "x",
        "device_type": "switch",
        "credential_id": 999,
    }
    r = await client.post("/api/v1/devices", headers=admin_headers, json=device)
    assert r.status_code == 422


async def test_viewer_cannot_manage_credentials(client, admin_headers):
    await client.post(
        "/api/v1/auth/users",
        headers=admin_headers,
        json={"username": "viewer1", "password": "viewer-password-1", "role": "viewer"},
    )
    viewer = await login(client, "viewer1", "viewer-password-1")
    r = await client.post("/api/v1/credentials", headers=viewer, json=V2C)
    assert r.status_code == 403
