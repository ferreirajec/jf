"""The update-readiness checks run on request or on a schedule, kept per array, shown on the
Storage page, and the alerts that follow from them (and from the arrays' capacity)."""

# ruff: noqa: F811 - the fixtures imported from test_storage are used as arguments
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.alerts.evaluation import evaluate_alerts
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import Alert, Device, DeviceStatus, StorageReadiness, StorageReadinessLock
from app.storage import readiness_service
from app.storage.readiness_service import LOCK_STALE, check_due, due_arrays, utcnow
from tests.test_hpe_storage import _hpe
from tests.test_storage import users  # noqa: F401 - fixtures


async def _check(client, headers, device_id, expect=200) -> dict:
    r = await client.post(f"/api/v1/storage/systems/{device_id}/readiness", headers=headers)
    assert r.status_code == expect, r.text
    return r.json()


async def _alerts() -> dict[str, Alert]:
    async with SessionLocal() as db:
        await evaluate_alerts(db)
        await db.commit()
        rows = await db.scalars(select(Alert))
        return {a.key: a for a in rows}


async def test_manual_check_is_kept(client, users, nimble_sim):
    h = users["op"]
    device_id = await _hpe(client, users["admin"], nimble_sim, "hpe_nimble", "nimble-grp01")
    r = await client.get(f"/api/v1/storage/systems/{device_id}/readiness", headers=h)
    assert r.status_code == 404
    assert r.json()["detail"] == "The array has not been checked yet"
    r = await client.get("/api/v1/storage/summary", headers=h)
    (system,) = r.json()["systems"]
    assert system["readiness"] is None

    report = await _check(client, h, device_id)
    assert (report["trigger"], report["ready"]) == ("manual", True)
    assert (report["errors"], report["warnings"]) == (0, 2)

    r = await client.get(f"/api/v1/storage/systems/{device_id}/readiness", headers=h)
    assert r.json()["summary"] == "no errors, 2 warning(s)"
    assert r.json()["checks"] == report["checks"]
    (system,) = (await client.get("/api/v1/storage/summary", headers=h)).json()["systems"]
    assert system["readiness"]["summary"] == "no errors, 2 warning(s)"
    assert system["readiness"]["ready"] is True

    # The viewer can read it but not run it.
    r = await client.get(f"/api/v1/storage/systems/{device_id}/readiness", headers=users["view"])
    assert r.status_code == 200
    await _check(client, users["view"], device_id, expect=403)

    # An array that does not answer: the failure is kept, and reported.
    nimble_sim.state.fail = {"GET /v1/groups"}
    r = await _check(client, h, device_id, expect=502)
    assert "Internal error (simulated)" in r["detail"]
    r = await client.get(f"/api/v1/storage/systems/{device_id}/readiness/history", headers=h)
    history = r.json()
    assert [x["summary"] for x in history] == ["could not be checked", "no errors, 2 warning(s)"]
    assert "Internal error (simulated)" in history[0]["failure"]
    assert history[1]["checks"] == []  # the history lists results, not their checks


async def test_schedule(client, users, nimble_sim, wsapi_sim, monkeypatch):
    nimble = await _hpe(client, users["admin"], nimble_sim, "hpe_nimble", "nimble-grp01")
    cid = (await client.get("/api/v1/credentials", headers=users["admin"])).json()[0]["id"]
    # The same local user on both simulators.
    wsapi = await _hpe(client, users["admin"], wsapi_sim, "hpe_alletra", "alletra-mp01", cid=cid)
    async with SessionLocal() as db:
        assert await due_arrays(db) == [nimble, wsapi]
        # An array under an update is not checked by the schedule.
        await db.execute(
            update(Device).where(Device.id == wsapi).values(status=DeviceStatus.MAINTENANCE)
        )
        await db.commit()
        assert await check_due(db) == 1
        assert await due_arrays(db) == []
        rows = (await db.scalars(select(StorageReadiness))).all()
        assert [(r.device_id, r.trigger) for r in rows] == [(nimble, "scheduled")]

        # A day later it is due again; with the schedule off, never.
        old = rows[0].checked_at - timedelta(hours=25)
        await db.execute(update(StorageReadiness).values(checked_at=old))
        await db.commit()
        assert await due_arrays(db) == [nimble]
        monkeypatch.setattr(get_settings(), "storage_readiness_interval_hours", 0)
        assert await due_arrays(db) == []

        # Only the latest results are kept.
        monkeypatch.setattr(get_settings(), "storage_readiness_interval_hours", 24)
        monkeypatch.setattr(get_settings(), "storage_readiness_keep", 2)
        device = await db.get(Device, nimble)
        for _ in range(3):
            await readiness_service.run_readiness(db, device, "manual")
        rows = (await db.scalars(select(StorageReadiness))).all()
        assert len(rows) == 2


async def test_readiness_alert(client, users, wsapi_sim):
    h = users["op"]
    device_id = await _hpe(client, users["admin"], wsapi_sim, "hpe_alletra", "alletra-mp01")
    await _check(client, h, device_id)
    assert not [k for k in await _alerts() if k.startswith("readiness:")]

    wsapi_sim.state.node_down = True
    report = await _check(client, h, device_id)
    assert report["errors"] == 3
    alert = (await _alerts())[f"readiness:{device_id}"]
    assert (alert.category, alert.severity, alert.status) == ("readiness", "warning", "open")
    assert alert.title == "alletra-mp01: not ready for an update (3 error(s), 2 warning(s))"
    assert alert.detail.startswith("System: node(s) 1 not online")

    # The array could not be read: no readiness alert (reachability covers it).
    wsapi_sim.state.fail = {"GET /api/v1/system"}
    await _check(client, h, device_id, expect=502)
    assert (await _alerts())[f"readiness:{device_id}"].status == "resolved"

    wsapi_sim.state.fail = set()
    wsapi_sim.state.node_down = False
    await _check(client, h, device_id)
    assert (await _alerts())[f"readiness:{device_id}"].status == "resolved"


@pytest.mark.parametrize("kind", ["nimble", "wsapi"])
async def test_capacity_alert_names(client, users, nimble_sim, wsapi_sim, kind):
    """Each array's own term; one alert for the shared free space of the CPGs."""
    if kind == "nimble":
        pool = nimble_sim.state.data["pools"][0]
        pool["usage"], pool["free_space"] = int(pool["capacity"] * 0.95), pool["capacity"] // 20
        device_id = await _hpe(client, users["admin"], nimble_sim, "hpe_nimble", "nimble-grp01")
        alert = (await _alerts())[f"capacity:{device_id}:default"]
        assert alert.title == "nimble-grp01: pool default 95% used"
    else:
        wsapi_sim.state.data["capacity"]["allCapacity"]["freeMiB"] = 1024 * 1024  # 1 TiB
        device_id = await _hpe(client, users["admin"], wsapi_sim, "hpe_alletra", "alletra-mp01")
        alerts = await _alerts()
        assert [k for k in alerts if k.startswith("capacity:")] == [f"capacity:{device_id}:system"]
        alert = alerts[f"capacity:{device_id}:system"]
        assert alert.title == "alletra-mp01: system 96% used"
        assert alert.detail.startswith("1.0 TiB free of 24.0 TiB")


async def test_one_run_at_a_time(client, users, nimble_sim):
    """A check of the array is running (manual, or another worker): the next one is refused,
    the schedule skips the array, and a lock left by a run that died is taken over."""
    h = users["op"]
    device_id = await _hpe(client, users["admin"], nimble_sim, "hpe_nimble", "nimble-grp01")
    async with SessionLocal() as db:
        db.add(StorageReadinessLock(device_id=device_id, started_at=utcnow()))
        await db.commit()

        r = await _check(client, h, device_id, expect=409)
        assert r["detail"] == "nimble-grp01: the checks are already running"
        assert await due_arrays(db) == []
        assert await check_due(db) == 0
        assert not (await db.scalars(select(StorageReadiness))).all()

        # A lock older than LOCK_STALE: the run that took it died.
        old = utcnow() - LOCK_STALE - timedelta(minutes=1)
        await db.execute(update(StorageReadinessLock).values(started_at=old))
        await db.commit()
    await _check(client, h, device_id)
    async with SessionLocal() as db:
        # The lock is released after the run, also when the array could not be read.
        assert not (await db.scalars(select(StorageReadinessLock))).all()
        nimble_sim.state.fail = {"GET /v1/groups"}
        await _check(client, h, device_id, expect=502)
        assert not (await db.scalars(select(StorageReadinessLock))).all()
        assert len((await db.scalars(select(StorageReadiness))).all()) == 2
