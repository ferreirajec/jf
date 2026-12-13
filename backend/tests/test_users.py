from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.core.config import get_settings
from app.core.security import password_problem
from app.db.session import SessionLocal
from app.main import seed_admin
from app.models import User
from tests.conftest import login

GOOD = "Blue-heron-4417"
USERS = "/api/v1/auth/users"


async def _user(client, headers, username, role="viewer", **extra) -> dict:
    r = await client.post(
        USERS, headers=headers, json={"username": username, "password": GOOD, "role": role, **extra}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _login(client, username, password):
    return await client.post(
        "/api/v1/auth/login", data={"username": username, "password": password}
    )


def test_password_policy():
    assert password_problem("short", "x") == "the password must have at least 12 characters"
    assert password_problem("Password123!!", "x") == "the password is too common"
    assert password_problem("Welcome-2026!", "x") == "the password is too common"
    assert password_problem("maria-is-here-2026", "maria") == (
        "the password must not contain the username"
    )
    assert password_problem("123456789012", "x") == "the password must not be only digits"
    assert password_problem("abababababab", "x") is not None
    assert password_problem("x" * 129, "x") is not None
    assert password_problem(GOOD, "maria") is None
    assert password_problem("correct horse battery staple", "maria") is None


async def test_manage_users(client, admin_headers):
    r = await client.post(
        USERS, headers=admin_headers, json={"username": "maria", "password": "maria-2026-pass!"}
    )
    assert r.status_code == 422 and "username" in r.json()["detail"]
    maria = await _user(client, admin_headers, "maria", "operator", full_name="Maria S.")
    assert (maria["role"], maria["must_change_password"], maria["locked_until"]) == (
        "operator",
        False,
        None,
    )
    users = (await client.get(USERS, headers=admin_headers)).json()
    assert [u["username"] for u in users] == ["admin", "maria"]

    headers = await login(client, "maria", GOOD)
    assert (await client.get(USERS, headers=headers)).status_code == 403
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["last_login_at"] is not None

    # A role change signs the user out: the old token no longer works.
    r = await client.patch(f"{USERS}/{maria['id']}", headers=admin_headers, json={"role": "viewer"})
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401
    headers = await login(client, "maria", GOOD)

    r = await client.patch(f"{USERS}/{maria['id']}", headers=admin_headers, json={"role": None})
    assert r.status_code == 422

    # Disabled: signed out at once, and cannot log in.
    r = await client.patch(
        f"{USERS}/{maria['id']}", headers=admin_headers, json={"is_active": False}
    )
    assert r.json()["is_active"] is False
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401
    assert (await _login(client, "maria", GOOD)).status_code == 401
    await client.patch(f"{USERS}/{maria['id']}", headers=admin_headers, json={"is_active": True})
    headers = await login(client, "maria", GOOD)

    # Sign out everywhere (lost laptop).
    r = await client.post(f"{USERS}/{maria['id']}/sign-out", headers=admin_headers)
    assert r.status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_last_admin_and_self(client, admin_headers):
    me = (await client.get("/api/v1/auth/me", headers=admin_headers)).json()
    url = f"{USERS}/{me['id']}"
    r = await client.patch(url, headers=admin_headers, json={"is_active": False})
    assert r.status_code == 409 and "your own account" in r.text
    r = await client.patch(url, headers=admin_headers, json={"role": "viewer"})
    assert r.status_code == 409 and "last active admin" in r.text

    second = await _user(client, admin_headers, "root2", "admin")
    r = await client.patch(url, headers=admin_headers, json={"role": "operator"})
    assert r.status_code == 200  # another admin remains
    other = await login(client, "root2", GOOD)
    r = await client.patch(f"{USERS}/{second['id']}", headers=other, json={"role": "viewer"})
    assert r.status_code == 409 and "last active admin" in r.text


async def test_change_own_password(client, admin_headers):
    await _user(client, admin_headers, "joao", "viewer")
    headers = await login(client, "joao", GOOD)
    url = "/api/v1/auth/password"

    r = await client.post(
        url, headers=headers, json={"current_password": "wrong", "new_password": "x"}
    )
    assert r.status_code == 422 and "current password is wrong" in r.text
    r = await client.post(
        url, headers=headers, json={"current_password": GOOD, "new_password": GOOD}
    )
    assert r.status_code == 422 and "different" in r.text
    r = await client.post(
        url, headers=headers, json={"current_password": GOOD, "new_password": "password-2026"}
    )
    assert r.status_code == 422 and "too common" in r.text

    r = await client.post(
        url,
        headers=headers,
        json={"current_password": GOOD, "new_password": "Green-otter-8830"},
    )
    assert r.status_code == 200
    new = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get("/api/v1/auth/me", headers=new)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401  # old one
    assert (await _login(client, "joao", GOOD)).status_code == 401
    assert (await _login(client, "joao", "Green-otter-8830")).status_code == 200


async def test_forced_change_and_reset(client, admin_headers):
    user = await _user(client, admin_headers, "ana", "operator", must_change_password=True)
    assert user["must_change_password"] is True
    headers = await login(client, "ana", GOOD)
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["must_change_password"] is True
    r = await client.get("/api/v1/devices", headers=headers)
    assert r.status_code == 403 and r.json()["detail"] == "Password change required"

    r = await client.post(
        "/api/v1/auth/password",
        headers=headers,
        json={"current_password": GOOD, "new_password": "Green-otter-8830"},
    )
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get("/api/v1/devices", headers=headers)).status_code == 200

    # The admin resets it (forgotten): a temporary one, to be changed again.
    r = await client.post(
        f"{USERS}/{user['id']}/password", headers=admin_headers, json={"password": "x"}
    )
    assert r.status_code == 422
    r = await client.post(
        f"{USERS}/{user['id']}/password", headers=admin_headers, json={"password": GOOD}
    )
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    assert (await client.get("/api/v1/devices", headers=headers)).status_code == 401
    headers = await login(client, "ana", GOOD)
    assert (await client.get("/api/v1/devices", headers=headers)).status_code == 403


async def test_lockout(client, admin_headers, monkeypatch):
    monkeypatch.setattr(get_settings(), "login_max_failures", 3)
    user = await _user(client, admin_headers, "rui")
    for _ in range(3):
        r = await _login(client, "rui", "wrong-password")
        assert r.status_code == 401
    # Locked: even the right password is refused, with the same answer.
    r = await _login(client, "rui", GOOD)
    assert r.status_code == 401 and "temporarily locked" in r.json()["detail"]
    nobody = await _login(client, "nobody", "x")
    assert nobody.json() == r.json()  # does not tell whether the user exists

    listed = {u["username"]: u for u in (await client.get(USERS, headers=admin_headers)).json()}
    assert listed["rui"]["locked_until"] is not None

    r = await client.post(f"{USERS}/{user['id']}/unlock", headers=admin_headers)
    assert r.json()["locked_until"] is None
    assert (await _login(client, "rui", GOOD)).status_code == 200

    # The lock ends by itself.
    for _ in range(3):
        await _login(client, "rui", "wrong-password")
    async with SessionLocal() as db:
        await db.execute(
            update(User)
            .where(User.id == user["id"])
            .values(locked_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
    assert (await _login(client, "rui", GOOD)).status_code == 200


async def test_refresh_follows_revocation(client, admin_headers):
    user = await _user(client, admin_headers, "eva")
    tokens = (await _login(client, "eva", GOOD)).json()
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200
    await client.post(f"{USERS}/{user['id']}/sign-out", headers=admin_headers)
    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 401


@pytest.mark.parametrize("must_change", [True, False])
async def test_first_admin(monkeypatch, must_change):
    from sqlalchemy import delete, select

    async with SessionLocal() as db:
        await db.execute(delete(User))
        await db.commit()
    monkeypatch.setattr(get_settings(), "first_admin_must_change_password", must_change)
    await seed_admin()
    async with SessionLocal() as db:
        admin = await db.scalar(select(User))
    assert admin.must_change_password is must_change
