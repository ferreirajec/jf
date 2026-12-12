"""Alerts: evaluation, API and notification channels (e-mail and webhooks)."""

# ruff: noqa: F811  (the fixtures imported from test_storage are parameters below)

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.alerts import notify as notify_module
from app.alerts.evaluation import evaluate_alerts
from app.alerts.notify import notify
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import (
    Alert,
    Device,
    FirmwareBaseline,
    HealthSensor,
    Job,
    NotificationChannel,
    StoragePool,
    User,
)
from tests.test_storage import users  # noqa: F401

TIB = 1024**4


async def _seed() -> dict[str, int]:
    """One device for each kind of alert, a job waiting for approval and a failed one."""
    async with SessionLocal() as db:
        admin = await db.scalar(select(User).where(User.username == "admin"))
        down = Device(
            hostname="sw-down",
            management_ip="192.0.2.1",
            vendor="Cisco",
            device_type="switch",
            status="unreachable",
            last_discovery_error="SNMP: No SNMP response received before timeout",
        )
        hot = Device(
            hostname="sw-hot",
            management_ip="192.0.2.2",
            vendor="Cisco",
            device_type="switch",
            status="online",
            health_status="warning",
            firmware_version="17.9.4a",
        )
        old = Device(
            hostname="sw-old",
            management_ip="192.0.2.3",
            vendor="Cisco",
            device_type="switch",
            status="online",
            health_status="ok",
            firmware_version="17.6.1",
        )
        array = Device(
            hostname="ontap-lab",
            management_ip="192.0.2.4",
            vendor="NetApp",
            device_type="storage",
            status="online",
            health_status="ok",
        )
        db.add_all([down, hot, old, array])
        await db.flush()
        db.add_all(
            [
                HealthSensor(
                    device_id=hot.id,
                    kind="temperature",
                    name="Inlet",
                    status="warning",
                    source="snmp",
                    value=48,
                    unit="C",
                ),
                HealthSensor(
                    device_id=hot.id, kind="fan", name="Fan 1", status="ok", source="snmp"
                ),
                FirmwareBaseline(
                    name="Cisco switches", vendor="Cisco", approved_versions=["17.9.4a", "17.9.5"]
                ),
                StoragePool(
                    device_id=array.id,
                    name="aggr1",
                    size_bytes=20 * TIB,
                    used_bytes=int(18.6 * TIB),
                    available_bytes=int(1.4 * TIB),
                ),
                StoragePool(
                    device_id=array.id,
                    name="aggr2",
                    size_bytes=20 * TIB,
                    used_bytes=8 * TIB,
                    available_bytes=12 * TIB,
                ),
                Job(
                    kind="firmware-upgrade",
                    name="Upgrade core",
                    status="pending-approval",
                    params={},
                    created_by_id=admin.id,
                    comment="CHG-1",
                ),
                Job(
                    kind="storage-provision",
                    name="Create vol1",
                    status="failed",
                    params={},
                    finished_at=datetime.now(UTC) - timedelta(hours=1),
                ),
                Job(
                    kind="storage-provision",
                    name="Old failure",
                    status="failed",
                    params={},
                    finished_at=datetime.now(UTC) - timedelta(days=3),
                ),
            ]
        )
        await db.commit()
        jobs = {j.name: j.id for j in (await db.scalars(select(Job))).all()}
        return {
            "down": down.id,
            "hot": hot.id,
            "old": old.id,
            "array": array.id,
            "approval": jobs["Upgrade core"],
            "failed": jobs["Create vol1"],
        }


async def _evaluate():
    async with SessionLocal() as db:
        return await evaluate_alerts(db)


async def _alerts() -> dict[str, Alert]:
    async with SessionLocal() as db:
        return {a.key: a for a in (await db.scalars(select(Alert))).all()}


async def test_evaluation_raises_updates_and_resolves():
    ids = await _seed()
    changes = await _evaluate()
    found = {a.key: a for a in changes.opened}
    assert set(found) == {
        f"reachability:{ids['down']}",
        f"health:{ids['hot']}",
        f"compliance:{ids['old']}",
        f"capacity:{ids['array']}:aggr1",
        f"job-approval:{ids['approval']}",
        f"job-failed:{ids['failed']}",
    }
    down = found[f"reachability:{ids['down']}"]
    assert (down.severity, down.title) == ("critical", "sw-down is unreachable")
    assert down.detail.startswith("SNMP: No SNMP response")
    hot = found[f"health:{ids['hot']}"]
    assert (hot.severity, hot.detail) == ("warning", "Inlet: warning (48 C)")
    old = found[f"compliance:{ids['old']}"]
    assert old.title == "sw-old: firmware 17.6.1 is not approved"
    assert old.detail == "Baseline Cisco switches approves 17.9.4a, 17.9.5."
    pool = found[f"capacity:{ids['array']}:aggr1"]
    assert (pool.severity, pool.title) == ("warning", "ontap-lab: aggregate aggr1 93% used")
    assert pool.detail.startswith("1.4 TiB free of 20.0 TiB")
    approval = found[f"job-approval:{ids['approval']}"]
    assert (approval.severity, approval.detail) == ("info", "Requested by admin: CHG-1")
    assert found[f"job-failed:{ids['failed']}"].title == f"Job {ids['failed']} failed: Create vol1"

    # Nothing changed: nothing new, the same alerts.
    assert not await _evaluate()
    assert len(await _alerts()) == 6

    # Worse: the health alert, acknowledged meanwhile, opens again as critical.
    async with SessionLocal() as db:
        alert = await db.scalar(select(Alert).where(Alert.key == f"health:{ids['hot']}"))
        alert.status, alert.acknowledged_by = "acknowledged", "oper"
        device = await db.get(Device, ids["hot"])
        device.health_status = "critical"
        await db.commit()
    changes = await _evaluate()
    assert [a.key for a in changes.escalated] == [f"health:{ids['hot']}"]
    alert = (await _alerts())[f"health:{ids['hot']}"]
    assert (alert.status, alert.severity, alert.acknowledged_by) == ("open", "critical", None)

    # Conditions clear: their alerts resolve; the failed job's stays.
    async with SessionLocal() as db:
        for key in ("down", "hot"):
            d = await db.get(Device, ids[key])
            d.status, d.health_status = "online", "ok"
        (await db.get(Device, ids["old"])).firmware_version = "17.9.5"
        (await db.get(Job, ids["approval"])).status = "scheduled"
        pool = await db.scalar(select(StoragePool).where(StoragePool.name == "aggr1"))
        pool.used_bytes = 10 * TIB
        await db.commit()
    changes = await _evaluate()
    assert len(changes.resolved) == 5
    left = {k: a.status for k, a in (await _alerts()).items() if a.status != "resolved"}
    assert left == {f"job-failed:{ids['failed']}": "open"}

    # A deleted device: its alert resolves.
    async with SessionLocal() as db:
        (await db.get(Device, ids["down"])).status = "unreachable"
        await db.commit()
    assert len((await _evaluate()).opened) == 1
    async with SessionLocal() as db:
        await db.delete(await db.get(Device, ids["down"]))
        await db.commit()
    resolved = (await _evaluate()).resolved
    assert [a.hostname for a in resolved] == ["sw-down"]  # the name stays


async def test_capacity_critical(monkeypatch):
    ids = await _seed()
    async with SessionLocal() as db:
        pool = await db.scalar(select(StoragePool).where(StoragePool.name == "aggr1"))
        pool.used_bytes = int(19.6 * TIB)
        await db.commit()
    changes = await _evaluate()
    pool = next(a for a in changes.opened if a.key == f"capacity:{ids['array']}:aggr1")
    assert pool.severity == "critical"


async def test_api(client, users):
    ids = await _seed()
    r = await client.post("/api/v1/alerts/evaluate", headers=users["op"])
    assert r.status_code == 403
    r = await client.post("/api/v1/alerts/evaluate", headers=users["admin"])
    assert r.json() == {"opened": 6, "escalated": 0, "resolved": 0, "notifications": 0}

    r = await client.get("/api/v1/alerts", headers=users["view"])
    body = r.json()
    assert body["total"] == 6
    assert [a["severity"] for a in body["items"]] == [
        "critical",
        "warning",
        "warning",
        "warning",
        "warning",
        "info",
    ]
    summary = (await client.get("/api/v1/alerts/summary", headers=users["view"])).json()
    assert summary == {"critical": 1, "warning": 4, "info": 1, "open": 6}

    by_key = {a["key"]: a for a in body["items"]}
    down = by_key[f"reachability:{ids['down']}"]
    failed = by_key[f"job-failed:{ids['failed']}"]
    assert (down["can_resolve"], failed["can_resolve"]) == (False, True)

    url = f"/api/v1/alerts/{down['id']}"
    assert (await client.post(f"{url}/acknowledge", headers=users["view"])).status_code == 403
    r = await client.post(f"{url}/acknowledge", headers=users["op"])
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["acknowledged_by"]) == ("acknowledged", "oper")
    assert (await client.post(f"{url}/acknowledge", headers=users["op"])).status_code == 409
    r = await client.post(f"{url}/resolve", headers=users["op"])
    assert r.status_code == 409
    assert "resolves by itself" in r.json()["detail"]

    r = await client.post(f"/api/v1/alerts/{failed['id']}/resolve", headers=users["stor"])
    assert (r.json()["status"], r.json()["resolved_by"]) == ("resolved", "stor")
    # Not raised again by the next evaluation.
    r = await client.post("/api/v1/alerts/evaluate", headers=users["admin"])
    assert r.json()["opened"] == 0

    summary = (await client.get("/api/v1/alerts/summary", headers=users["view"])).json()
    assert summary == {"critical": 1, "warning": 3, "info": 1, "open": 4}
    resolved = (await client.get("/api/v1/alerts?status=resolved", headers=users["view"])).json()
    assert [a["key"] for a in resolved["items"]] == [f"job-failed:{ids['failed']}"]
    mine = await client.get(f"/api/v1/alerts?device_id={ids['array']}", headers=users["view"])
    assert [a["category"] for a in mine.json()["items"]] == ["capacity"]
    health = await client.get("/api/v1/alerts?category=health", headers=users["view"])
    assert health.json()["total"] == 1


# --- notification channels ---------------------------------------------------------------


async def test_channels_crud(client, users):
    url = "/api/v1/notification-channels"
    body = {
        "name": "noc-teams",
        "kind": "webhook",
        "webhook_format": "teams",
        "webhook_url": "https://example.webhook.office.com/workflows/abc?sig=SECRET",
        "min_severity": "critical",
        "categories": ["reachability", "health"],
    }
    assert (await client.post(url, headers=users["stor"], json=body)).status_code == 403
    r = await client.post(url, headers=users["admin"], json=body)
    assert r.status_code == 201, r.text
    channel = r.json()
    assert "SECRET" not in r.text
    assert channel["webhook_host"] == "example.webhook.office.com"
    assert channel["has_webhook_url"] is True
    async with SessionLocal() as db:
        stored = await db.get(NotificationChannel, channel["id"])
        assert "SECRET" not in stored.secret  # encrypted
        assert stored.webhook_url.endswith("sig=SECRET")

    assert (await client.post(url, headers=users["admin"], json=body)).status_code == 409
    r = await client.post(
        url, headers=users["admin"], json={"name": "mail", "kind": "email", "recipients": []}
    )
    assert r.status_code == 422
    r = await client.post(
        url,
        headers=users["admin"],
        json={"name": "mail", "kind": "email", "recipients": ["noc.example.com"]},
    )
    assert r.status_code == 422
    r = await client.post(url, headers=users["admin"], json={"name": "hook", "kind": "webhook"})
    assert r.status_code == 422

    r = await client.patch(
        f"{url}/{channel['id']}",
        headers=users["admin"],
        json={"min_severity": "warning", "enabled": False},
    )
    assert (r.json()["min_severity"], r.json()["enabled"], r.json()["has_webhook_url"]) == (
        "warning",
        False,
        True,
    )
    listed = (await client.get(url, headers=users["admin"])).json()
    assert [c["name"] for c in listed] == ["noc-teams"]
    assert (await client.get(url, headers=users["op"])).status_code == 403
    assert (
        await client.delete(f"{url}/{channel['id']}", headers=users["admin"])
    ).status_code == 204


@pytest.fixture
def webhook(monkeypatch):
    """Webhook requests, answered by ``webhook.status``."""

    class Hook:
        status = 200
        requests: list[tuple[str, dict]] = []

    hook = Hook()
    hook.requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        hook.requests.append((str(request.url), json.loads(request.content)))
        return httpx.Response(hook.status, text="no" if hook.status >= 400 else "ok")

    monkeypatch.setattr(
        notify_module,
        "http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(get_settings(), "public_url", "https://dcm.example.com")
    return hook


async def _channel(**fields) -> int:
    url = fields.pop("url", None)
    async with SessionLocal() as db:
        channel = NotificationChannel(
            **{
                "enabled": True,
                "min_severity": "warning",
                "categories": [],
                "notify_resolved": True,
                "recipients": [],
                **fields,
            }
        )
        if url:
            channel.webhook_url = url
        db.add(channel)
        await db.commit()
        return channel.id


async def _evaluate_and_notify() -> int:
    async with SessionLocal() as db:
        return await notify(db, await evaluate_alerts(db))


async def test_webhooks(webhook):
    ids = await _seed()
    await _channel(name="all", kind="webhook", webhook_format="generic", url="https://h/all")
    await _channel(
        name="slack",
        kind="webhook",
        webhook_format="slack",
        url="https://hooks.slack.test/x",
        min_severity="critical",
    )
    await _channel(
        name="teams",
        kind="webhook",
        webhook_format="teams",
        url="https://teams.test/wf",
        categories=["capacity"],
        notify_resolved=False,
    )
    await _channel(name="off", kind="webhook", url="https://h/off", enabled=False)

    assert await _evaluate_and_notify() == 3
    sent = dict(webhook.requests)
    generic = sent["https://h/all"]
    assert generic["title"] == "[DCM] 5 alert(s)"  # the info one (approval) is below warning
    assert {a["key"] for a in generic["alerts"]} == {
        f"reachability:{ids['down']}",
        f"health:{ids['hot']}",
        f"compliance:{ids['old']}",
        f"capacity:{ids['array']}:aggr1",
        f"job-failed:{ids['failed']}",
    }
    assert generic["url"] == "https://dcm.example.com/alerts"
    assert "CRITICAL - sw-down is unreachable" in generic["text"]
    assert sent["https://hooks.slack.test/x"] == {
        "text": "*[DCM] CRITICAL: sw-down is unreachable*\n"
        "CRITICAL - sw-down is unreachable\n"
        "    SNMP: No SNMP response received before timeout\n\n"
        "Alerts: https://dcm.example.com/alerts\n"
    }
    card = sent["https://teams.test/wf"]["attachments"][0]["content"]
    assert card["type"] == "AdaptiveCard"
    texts = [b["text"] for b in card["body"]]
    assert texts[:2] == [
        "[DCM] WARNING: ontap-lab: aggregate aggr1 93% used",
        "WARNING - ontap-lab: aggregate aggr1 93% used",
    ]
    assert card["actions"][0]["url"] == "https://dcm.example.com/alerts"

    # Resolved: to the channels that want it.
    webhook.requests.clear()
    async with SessionLocal() as db:
        d = await db.get(Device, ids["down"])
        d.status = "online"
        pool = await db.scalar(select(StoragePool).where(StoragePool.name == "aggr1"))
        pool.used_bytes = 10 * TIB
        await db.commit()
    assert await _evaluate_and_notify() == 2
    sent = dict(webhook.requests)
    assert set(sent) == {"https://h/all", "https://hooks.slack.test/x"}
    assert sent["https://h/all"]["title"] == "[DCM] 2 resolved"
    assert sent["https://hooks.slack.test/x"]["text"].startswith(
        "*[DCM] RESOLVED: sw-down is unreachable*"
    )

    # Nothing new: nothing sent.
    webhook.requests.clear()
    assert await _evaluate_and_notify() == 0
    assert webhook.requests == []


async def test_failures_are_recorded(client, users, webhook):
    await _seed()
    cid = await _channel(name="hook", kind="webhook", url="https://h/hook")
    webhook.status = 500
    assert await _evaluate_and_notify() == 0
    async with SessionLocal() as db:
        channel = await db.get(NotificationChannel, cid)
        assert channel.last_error == "webhook answered HTTP 500: no"
        assert channel.last_sent_at is None

    webhook.status = 200
    r = await client.post(f"/api/v1/notification-channels/{cid}/test", headers=users["admin"])
    assert r.json() == {"ok": True, "error": None}
    assert webhook.requests[-1][1]["title"] == (
        "[DCM] INFO: Test notification from DataCenter Manager"
    )
    listed = (await client.get("/api/v1/notification-channels", headers=users["admin"])).json()
    assert listed[0]["last_error"] is None and listed[0]["last_sent_at"]


class FakeSMTP:
    sent: list = []
    calls: list = []

    def __init__(self, host, port, timeout=None, context=None):
        self.calls.append(("connect", host, port))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.calls.append(("starttls",))

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, message):
        self.sent.append(message)


async def test_email(client, users, monkeypatch):
    await _seed()
    cid = await _channel(
        name="noc-mail",
        kind="email",
        recipients=["noc@example.com", "oncall@example.com"],
        min_severity="critical",
    )
    # Without an SMTP server.
    r = await client.post(f"/api/v1/notification-channels/{cid}/test", headers=users["admin"])
    assert r.json() == {"ok": False, "error": "no SMTP server configured (SMTP_HOST)"}

    settings = get_settings()
    for key, value in {
        "smtp_host": "smtp.example.com",
        "smtp_username": "dcm",
        "smtp_password": "smtp-pass",
        "smtp_from": "dcm@example.com",
    }.items():
        monkeypatch.setattr(settings, key, value)
    FakeSMTP.sent, FakeSMTP.calls = [], []
    monkeypatch.setattr(notify_module.smtplib, "SMTP", FakeSMTP)
    assert await _evaluate_and_notify() == 1
    assert FakeSMTP.calls == [
        ("connect", "smtp.example.com", 587),
        ("starttls",),
        ("login", "dcm", "smtp-pass"),
    ]
    message = FakeSMTP.sent[0]
    assert message["To"] == "noc@example.com, oncall@example.com"
    assert message["From"] == "dcm@example.com"
    assert message["Subject"] == "[DCM] CRITICAL: sw-down is unreachable"
    assert "SNMP: No SNMP response" in message.get_content()

    # An SMTP error is recorded on the channel.
    class Refusing(FakeSMTP):
        def login(self, user, password):
            import smtplib

            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr(notify_module.smtplib, "SMTP", Refusing)
    r = await client.post(f"/api/v1/notification-channels/{cid}/test", headers=users["admin"])
    assert r.json()["ok"] is False
    assert r.json()["error"].startswith("SMTP: SMTPAuthenticationError")
