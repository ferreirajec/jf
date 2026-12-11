from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import Device, DiscoveryRun
from app.workers import tasks


async def test_queue_stale_devices(client, admin_headers, monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(tasks.discover_device, "delay", sent.append)
    r = await client.post(
        "/api/v1/credentials",
        headers=admin_headers,
        json={"name": "v2c", "kind": "snmp-v2c", "community": "public"},
    )
    cid = r.json()["id"]
    for name, ip in [("never", "10.0.0.1"), ("fresh", "10.0.0.2"), ("stale", "10.0.0.3")]:
        await client.post(
            "/api/v1/devices",
            headers=admin_headers,
            json={
                "hostname": name,
                "management_ip": ip,
                "vendor": "x",
                "device_type": "switch",
                "credential_id": cid,
            },
        )
    await client.post(
        "/api/v1/devices",
        headers=admin_headers,
        json={
            "hostname": "no-cred",
            "management_ip": "10.0.0.4",
            "vendor": "x",
            "device_type": "switch",
        },
    )
    async with SessionLocal() as db:
        now = datetime.now(UTC)
        devices = {d.hostname: d for d in await db.scalars(select(Device))}
        devices["fresh"].last_discovered_at = now - timedelta(minutes=5)
        devices["stale"].last_discovered_at = now - timedelta(hours=3)
        await db.commit()

        assert await tasks._queue_stale(db) == 2
        queued = {r.device_id for r in await db.scalars(select(DiscoveryRun))}
        assert queued == {devices["never"].id, devices["stale"].id}
        # Runs now pending: a second pass queues nothing.
        assert await tasks._queue_stale(db) == 0
    assert len(sent) == 2
