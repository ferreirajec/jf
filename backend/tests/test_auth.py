from tests.conftest import login


async def test_login_and_me(client, admin_headers):
    r = await client.get("/api/v1/auth/me", headers=admin_headers)
    assert r.status_code == 200
    assert r.json()["username"] == "admin"
    assert r.json()["role"] == "admin"


async def test_wrong_password(client):
    r = await client.post("/api/v1/auth/login", data={"username": "admin", "password": "nope"})
    assert r.status_code == 401


async def test_refresh(client):
    r = await client.post(
        "/api/v1/auth/login", data={"username": "admin", "password": "admin-password-123"}
    )
    tokens = r.json()
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200
    # An access token must not work as a refresh token.
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["access_token"]})
    assert r.status_code == 401


async def test_requires_auth(client):
    assert (await client.get("/api/v1/devices")).status_code == 401


async def test_viewer_cannot_create_users_or_devices(client, admin_headers):
    r = await client.post(
        "/api/v1/auth/users",
        headers=admin_headers,
        json={"username": "viewer1", "password": "viewer-password-1", "role": "viewer"},
    )
    assert r.status_code == 201
    viewer = await login(client, "viewer1", "viewer-password-1")

    r = await client.post(
        "/api/v1/auth/users",
        headers=viewer,
        json={"username": "x-user", "password": "another-password", "role": "admin"},
    )
    assert r.status_code == 403
    r = await client.post(
        "/api/v1/devices",
        headers=viewer,
        json={
            "hostname": "sw1",
            "management_ip": "10.0.0.1",
            "vendor": "cisco",
            "device_type": "switch",
        },
    )
    assert r.status_code == 403
    assert (await client.get("/api/v1/devices", headers=viewer)).status_code == 200
