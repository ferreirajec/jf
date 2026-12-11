DEVICE = {
    "hostname": "core-sw-01",
    "management_ip": "10.0.0.1",
    "vendor": "Arista",
    "model": "7050X3",
    "device_type": "switch",
    "site": "LIS1",
}


async def test_device_crud(client, admin_headers):
    r = await client.post("/api/v1/devices", headers=admin_headers, json=DEVICE)
    assert r.status_code == 201, r.text
    device = r.json()
    assert device["status"] == "unknown"

    r = await client.post("/api/v1/devices", headers=admin_headers, json=DEVICE)
    assert r.status_code == 409

    r = await client.patch(
        f"/api/v1/devices/{device['id']}",
        headers=admin_headers,
        json={"status": "online", "firmware_version": "4.30.1F"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "online"

    r = await client.get("/api/v1/devices", headers=admin_headers, params={"search": "core"})
    assert r.json()["total"] == 1

    r = await client.get("/api/v1/devices", headers=admin_headers, params={"status": "unreachable"})
    assert r.json()["total"] == 0

    r = await client.delete(f"/api/v1/devices/{device['id']}", headers=admin_headers)
    assert r.status_code == 204
    r = await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)
    assert r.status_code == 404


async def test_invalid_ip(client, admin_headers):
    r = await client.post(
        "/api/v1/devices", headers=admin_headers, json={**DEVICE, "management_ip": "not-an-ip"}
    )
    assert r.status_code == 422


async def test_health(client):
    assert (await client.get("/api/v1/health")).json() == {"status": "ok"}
    assert (await client.get("/api/v1/health/ready")).status_code == 200
