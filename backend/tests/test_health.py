from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import HealthSensor
from app.plugins.base import HealthSensorInfo
from app.plugins.health import apply_thresholds, overall_status, scaled
from tests.test_discovery import _credential, _device, _discover


def _sensor(status: str, value: float | None = None, **kw) -> HealthSensorInfo:
    return HealthSensorInfo(
        kind="temperature", name="t", status=status, source="x", value=value, **kw
    )


def test_scaled_values():
    assert scaled(512, 9, 1) == 51.2  # units, one decimal
    assert scaled(12000, 8, 0) == 12.0  # milli
    assert scaled(3, 10, 0) == 3000.0  # kilo
    assert scaled(None, 9, 0) is None


def test_thresholds_and_overall_status():
    s = _sensor("ok", 88.5, threshold_warning=85, threshold_critical=95)
    apply_thresholds(s)
    assert s.status == "warning"
    s = _sensor("ok", 96, threshold_warning=85, threshold_critical=95)
    apply_thresholds(s)
    assert s.status == "critical"
    s = _sensor("unknown", 99, threshold_critical=95)  # only ok readings are re-graded
    apply_thresholds(s)
    assert s.status == "unknown"

    assert overall_status(None) == "unknown"
    assert overall_status([]) == "unknown"
    assert overall_status([_sensor("unknown"), _sensor("not-present")]) == "unknown"
    assert overall_status([_sensor("ok"), _sensor("unknown")]) == "ok"
    assert overall_status([_sensor("ok"), _sensor("warning")]) == "warning"
    assert overall_status([_sensor("critical"), _sensor("warning")]) == "critical"


async def _discovered(client, headers, snmp_agent, queued_runs, community, hostname) -> int:
    cid = await _credential(
        client, headers, {"name": community, "kind": "snmp-v2c", "community": community}
    )
    device = await _device(
        client, headers, hostname=hostname, credential_id=cid, snmp_port=snmp_agent
    )
    assert (await _discover(client, headers, device["id"], queued_runs))["status"] == "success"
    return device["id"]


async def test_cisco_envmon_health(client, admin_headers, snmp_agent, queued_runs):
    did = await _discovered(client, admin_headers, snmp_agent, queued_runs, "cisco-switch", "sw1")
    health = (await client.get(f"/api/v1/devices/{did}/health", headers=admin_headers)).json()
    assert health["status"] == "warning"
    assert health["checked_at"]
    # Worst first.
    assert [(s["kind"], s["name"], s["status"]) for s in health["sensors"]] == [
        ("fan", "Switch 1 - FAN 2", "warning"),
        ("power-supply", "Sw1, PS2 Not Present", "not-present"),
        ("fan", "Switch 1 - FAN 1", "ok"),
        ("power-supply", "Sw1, PS1 Normal, RPS Not Present", "ok"),
        ("temperature", "Switch 1 - Inlet Temp Sensor", "ok"),
    ]
    temp = health["sensors"][-1]
    assert (temp["value"], temp["unit"], temp["threshold_critical"]) == (38.0, "°C", 60.0)
    assert temp["source"] == "cisco-envmon"

    device = (await client.get(f"/api/v1/devices/{did}", headers=admin_headers)).json()
    assert device["health_status"] == "warning"

    # Rediscovery replaces the readings.
    await _discover(client, admin_headers, did, queued_runs)
    async with SessionLocal() as db:
        rows = (await db.scalars(select(HealthSensor).where(HealthSensor.device_id == did))).all()
    assert len(rows) == 5


async def test_arista_entity_sensor_health(client, admin_headers, snmp_agent, queued_runs):
    did = await _discovered(client, admin_headers, snmp_agent, queued_runs, "arista-leaf", "leaf1")
    device = (await client.get(f"/api/v1/devices/{did}", headers=admin_headers)).json()
    assert (device["vendor"], device["model"], device["firmware_version"]) == (
        "Arista",
        "DCS-7050SX3-48YC8",
        "4.30.1F",
    )
    health = (await client.get(f"/api/v1/devices/{did}/health", headers=admin_headers)).json()
    assert health["status"] == "critical"
    by_name = {s["name"]: s for s in health["sensors"]}
    assert by_name["PowerSupply2/1"]["status"] == "critical"
    assert by_name["PowerSupply2/1"]["kind"] == "power-supply"  # from its parent entity
    chip = by_name["Switch chip temp sensor"]
    assert (chip["status"], chip["value"]) == ("warning", 88.5)
    assert (chip["threshold_warning"], chip["threshold_critical"]) == (85.0, 100.0)
    cpu = by_name["Cpu temp sensor"]
    assert (cpu["status"], cpu["value"], cpu["unit"]) == ("ok", 51.2, "°C")
    fan = by_name["Fan1/1 sensor"]
    assert (fan["kind"], fan["value"], fan["unit"]) == ("fan", 7800.0, "RPM")
    # Unavailable sensor: unknown, and its meaningless value is dropped.
    assert (by_name["Fan2/1 sensor"]["status"], by_name["Fan2/1 sensor"]["value"]) == (
        "unknown",
        None,
    )
    assert by_name["PowerSupply1/1"]["threshold_warning"] is None  # sentinel ignored


async def test_health_filter_and_summary(client, admin_headers, snmp_agent, queued_runs):
    await _discovered(client, admin_headers, snmp_agent, queued_runs, "cisco-switch", "sw1")
    await _discovered(client, admin_headers, snmp_agent, queued_runs, "arista-leaf", "leaf1")
    await _device(client, admin_headers, hostname="new-sw", management_ip="10.9.9.9")

    summary = (await client.get("/api/v1/devices/health-summary", headers=admin_headers)).json()
    assert summary == {"ok": 0, "warning": 1, "critical": 1, "unknown": 1}
    page = (
        await client.get("/api/v1/devices", params={"health": "critical"}, headers=admin_headers)
    ).json()
    assert [d["hostname"] for d in page["items"]] == ["leaf1"]


async def test_unreachable_device_health_becomes_unknown(
    client, admin_headers, snmp_agent, queued_runs
):
    did = await _discovered(client, admin_headers, snmp_agent, queued_runs, "cisco-switch", "sw1")
    r = await client.patch(f"/api/v1/devices/{did}", headers=admin_headers, json={"snmp_port": 9})
    assert r.status_code == 200
    assert (await _discover(client, admin_headers, did, queued_runs))["status"] == "failed"
    health = (await client.get(f"/api/v1/devices/{did}/health", headers=admin_headers)).json()
    assert health["status"] == "unknown"
    assert len(health["sensors"]) == 5  # last readings are kept for reference
