"""The audit trail: every change through the API recorded, secrets masked, readable by
admins and auditors only, exported as CSV and purged after the retention period."""

import csv
import io
from datetime import UTC, datetime, timedelta

from app.audit.service import mask, outcome_of, purge, target_of
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import AuditEvent
from tests.conftest import login


async def _user(client, headers, username, role):
    r = await client.post(
        "/api/v1/auth/users",
        headers=headers,
        json={"username": username, "password": f"{username}-pass-123", "role": role},
    )
    assert r.status_code == 201, r.text
    return await login(client, username, f"{username}-pass-123")


async def _events(client, headers, **params):
    r = await client.get("/api/v1/audit", headers=headers, params=params)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def test_helpers():
    assert target_of("/api/v1/devices/12/discover", "/api/v1") == ("devices", 12)
    assert target_of("/api/v1/firmware/images/3", "/api/v1") == ("firmware/images", 3)
    assert target_of("/api/v1/jobs/firmware-upgrade", "/api/v1") == ("jobs", None)
    assert target_of("/api/v1/auth/login", "/api/v1") == ("auth", None)
    assert mask(
        {
            "name": "x",
            "password": "p",
            "secrets": {"community": "c"},
            "enable_secret": None,
            "auth_password": "a",
            "url": "https://hooks/abc",
            "private_key": "-----BEGIN",
            "items": [{"priv_password": "z", "ok": 1}],
        }
    ) == {
        "name": "x",
        "password": "***",
        "secrets": "***",
        "enable_secret": None,
        "auth_password": "***",
        "url": "***",
        "private_key": "***",
        "items": [{"priv_password": "***", "ok": 1}],
    }
    assert outcome_of(201, "create_device") == "success"
    assert outcome_of(403, "create_device") == "denied"
    assert outcome_of(401, "login") == "failure"
    assert outcome_of(422, "create_device") == "failure"


async def test_changes_are_recorded(client, admin_headers):
    r = await client.post(
        "/api/v1/credentials",
        headers=admin_headers,
        json={"name": "lab-snmp", "kind": "snmp-v2c", "community": "s3cr3t-community"},
    )
    cred = r.json()["id"]
    r = await client.post(
        "/api/v1/devices",
        headers={**admin_headers, "X-Forwarded-For": "10.9.8.7", "User-Agent": "pytest"},
        json={
            "hostname": "core-sw-01",
            "management_ip": "10.0.0.1",
            "vendor": "Cisco",
            "device_type": "switch",
            "credential_id": cred,
        },
    )
    dev = r.json()["id"]
    await client.patch(f"/api/v1/devices/{dev}", headers=admin_headers, json={"site": "LIS1"})
    await client.delete(f"/api/v1/devices/{dev}", headers=admin_headers)
    await client.get("/api/v1/devices", headers=admin_headers)  # reads are not recorded

    events = await _events(client, admin_headers)
    actions = [(e["action"], e["target_type"], e["target_name"]) for e in events]
    assert actions[:4] == [
        ("delete_device", "devices", "core-sw-01"),  # named although it is gone
        ("update_device", "devices", "core-sw-01"),
        ("create_device", "devices", "core-sw-01"),
        ("create_credential", "credentials", "lab-snmp"),
    ]
    create = events[2]
    assert (create["username"], create["role"], create["outcome"], create["status_code"]) == (
        "admin",
        "admin",
        "success",
        201,
    )
    assert create["target_id"] == dev
    assert create["detail"]["request"]["hostname"] == "core-sw-01"
    assert create["detail"]["forwarded_for"] == "10.9.8.7"
    assert create["user_agent"] == "pytest" and create["request_id"]
    assert events[1]["detail"]["request"] == {"site": "LIS1"}
    # The community string never reaches the audit trail.
    r = await client.get("/api/v1/audit/export.csv", headers=admin_headers)
    assert "s3cr3t-community" not in r.text
    assert events[3]["detail"]["request"]["community"] == "***"
    # The login that started it all is there too.
    logins = await _events(client, admin_headers, action="login")
    assert logins and logins[0]["username"] == "admin" and logins[0]["outcome"] == "success"
    assert "password" not in str(logins[0]["detail"])


async def test_failures_and_denials(client, admin_headers):
    r = await client.post(
        "/api/v1/auth/login", data={"username": "admin", "password": "wrong-password"}
    )
    assert r.status_code == 401
    viewer = await _user(client, admin_headers, "vera", "viewer")
    r = await client.post(
        "/api/v1/devices",
        headers=viewer,
        json={"hostname": "x", "management_ip": "10.0.0.2", "vendor": "x", "device_type": "switch"},
    )
    assert r.status_code == 403
    r = await client.post(
        "/api/v1/devices",
        headers=admin_headers,
        json={
            "hostname": "y",
            "management_ip": "not-an-ip",
            "vendor": "x",
            "device_type": "switch",
        },
    )
    assert r.status_code == 422

    failed = await _events(client, admin_headers, outcome="failure")
    assert [(e["action"], e["username"]) for e in failed[:2]] == [
        ("create_device", "admin"),
        ("login", "admin"),
    ]
    assert "wrong-password" not in str(failed)
    assert failed[0]["detail"]["error"]  # the validation error is kept
    denied = await _events(client, admin_headers, outcome="denied")
    assert [(e["action"], e["username"], e["role"]) for e in denied] == [
        ("create_device", "vera", "viewer")
    ]
    assert denied[0]["detail"]["error"] == "Insufficient permissions"


async def test_who_can_read_and_export(client, admin_headers):
    auditor = await _user(client, admin_headers, "audrey", "auditor")
    operator = await _user(client, admin_headers, "otto", "operator")
    assert (await client.get("/api/v1/audit", headers=operator)).status_code == 403
    assert (await client.get("/api/v1/audit/export.csv", headers=operator)).status_code == 403
    events = await _events(client, auditor, user="admin", action="create_user")
    assert {e["target_name"] for e in events} == {"audrey", "otto"}
    # An auditor reads, but changes nothing.
    r = await client.post(
        "/api/v1/devices",
        headers=auditor,
        json={"hostname": "x", "management_ip": "10.0.0.2", "vendor": "x", "device_type": "switch"},
    )
    assert r.status_code == 403
    r = await client.get(
        "/api/v1/audit/export.csv", headers=auditor, params={"q": "otto", "action": "create_user"}
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert [(row["action"], row["target_name"]) for row in rows] == [("create_user", "otto")]
    actions = (await client.get("/api/v1/audit/actions", headers=auditor)).json()
    assert {"create_user", "login"} <= set(actions)


async def test_retention(client, admin_headers, monkeypatch):
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        for days in (400, 10):
            db.add(
                AuditEvent(
                    at=now - timedelta(days=days),
                    action="old" if days == 400 else "recent",
                    method="POST",
                    path="/api/v1/x",
                    status_code=200,
                    outcome="success",
                    detail={},
                )
            )
        await db.commit()
        assert await purge(db, now) == 1
        monkeypatch.setattr(get_settings(), "audit_retention_days", 0)
        assert await purge(db, now) == 0
    actions = {e["action"] for e in await _events(client, admin_headers)}
    assert "recent" in actions and "old" not in actions
