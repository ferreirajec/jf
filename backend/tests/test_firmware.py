import pytest

from app.firmware import Compliance, evaluate, select_baseline
from app.models import Device, FirmwareBaseline
from tests.conftest import login


def _b(id, vendor, versions, model=None, device_type=None):
    return FirmwareBaseline(
        id=id,
        name=f"b{id}",
        vendor=vendor,
        model_pattern=model,
        device_type=device_type,
        approved_versions=versions,
    )


def _d(vendor="Cisco", model="WS-C3750X-48P-S", fw="15.2(4)E10", device_type="switch"):
    return Device(
        id=1,
        hostname="x",
        vendor=vendor,
        model=model,
        firmware_version=fw,
        device_type=device_type,
    )


BASELINES = [
    _b(1, "cisco", ["15.2(7)E8"]),
    _b(2, "Cisco", ["15.2(4)E10", "15.2(4)E9"], model="WS-C3750X-*"),
    _b(3, "Cisco", ["15.2(7)E9"], model="WS-C3750X-48P-S"),
    _b(4, "Arista", ["4.30.1F"], device_type="switch"),
]


@pytest.mark.parametrize(
    ("device", "baseline_id"),
    [
        (_d(), 3),  # exact model wins
        (_d(model="WS-C3750X-24T-S"), 2),  # pattern
        (_d(model="C9300-48P"), 1),  # vendor only
        (_d(model=None), 1),
        (_d(vendor="ARISTA", model="DCS-7050"), 4),  # vendor match ignores case
        (_d(vendor="Arista", device_type="router"), None),  # device type narrows
        (_d(vendor="Juniper"), None),
    ],
)
def test_select_baseline(device, baseline_id):
    selected = select_baseline(device, BASELINES)
    assert (selected.id if selected else None) == baseline_id


def test_evaluate():
    pattern_only = [b for b in BASELINES if b.id in (1, 2)]
    assert evaluate(_d(), pattern_only).status == Compliance.COMPLIANT
    assert evaluate(_d(fw="15.2(4)e9"), pattern_only).status == Compliance.COMPLIANT
    result = evaluate(_d(fw="15.0(2)SE"), pattern_only)
    assert result.status == Compliance.NON_COMPLIANT
    assert result.target_version == "15.2(4)E10"
    assert evaluate(_d(fw=None), pattern_only).status == Compliance.UNKNOWN
    assert evaluate(_d(vendor="Juniper"), pattern_only).status == Compliance.NO_BASELINE


async def _add_devices(client, headers):
    for name, vendor, model, fw in [
        ("sw-ok", "Cisco", "WS-C3750X-48P-S", "15.2(4)E10"),
        ("sw-old", "Cisco", "WS-C3750X-24T-S", "15.0(2)SE11"),
        ("sw-new", "Cisco", "WS-C3750X-48P-S", None),
        ("fw-1", "Fortinet", "FG-100F", "7.2.8"),
    ]:
        r = await client.post(
            "/api/v1/devices",
            headers=headers,
            json={
                "hostname": name,
                "management_ip": "10.0.0.1",
                "vendor": vendor,
                "model": model,
                "device_type": "switch",
            },
        )
        did = r.json()["id"]
        if fw:
            await client.patch(
                f"/api/v1/devices/{did}", headers=headers, json={"firmware_version": fw}
            )


async def test_baselines_and_compliance_report(client, admin_headers):
    await _add_devices(client, admin_headers)
    r = await client.post(
        "/api/v1/firmware/baselines",
        headers=admin_headers,
        json={
            "name": "Catalyst 3750-X",
            "vendor": "Cisco",
            "model_pattern": "WS-C3750X-*",
            "approved_versions": [" 15.2(4)E10 ", "15.2(4)E10", ""],
            "notes": "golden",
        },
    )
    assert r.status_code == 201, r.text
    baseline = r.json()
    assert baseline["approved_versions"] == ["15.2(4)E10"]
    assert (baseline["device_count"], baseline["non_compliant_count"]) == (3, 1)

    report = (await client.get("/api/v1/firmware/compliance", headers=admin_headers)).json()
    assert report["summary"] == {
        "compliant": 1,
        "non-compliant": 1,
        "unknown": 1,
        "no-baseline": 1,
    }
    by_host = {d["hostname"]: d for d in report["devices"]}
    assert by_host["sw-old"]["status"] == "non-compliant"
    assert by_host["sw-old"]["target_version"] == "15.2(4)E10"
    assert by_host["fw-1"]["baseline_name"] is None

    r = await client.get(
        "/api/v1/firmware/compliance", headers=admin_headers, params={"status": "non-compliant"}
    )
    assert [d["hostname"] for d in r.json()["devices"]] == ["sw-old"]

    # Approving the old release makes the device compliant.
    r = await client.patch(
        f"/api/v1/firmware/baselines/{baseline['id']}",
        headers=admin_headers,
        json={"approved_versions": ["15.2(4)E10", "15.0(2)SE11"]},
    )
    assert r.json()["non_compliant_count"] == 0

    did = by_host["sw-old"]["device_id"]
    fw = (await client.get(f"/api/v1/devices/{did}/firmware", headers=admin_headers)).json()
    assert fw["compliance"]["status"] == "compliant"

    r = await client.delete(f"/api/v1/firmware/baselines/{baseline['id']}", headers=admin_headers)
    assert r.status_code == 204
    report = (await client.get("/api/v1/firmware/compliance", headers=admin_headers)).json()
    assert report["summary"]["no-baseline"] == 4


async def test_baseline_validation_and_permissions(client, admin_headers):
    bad = [
        {"name": "x", "vendor": "Cisco", "approved_versions": []},
        {"name": "x", "vendor": "Cisco", "approved_versions": ["  "]},
        {"name": "x", "vendor": "", "approved_versions": ["1"]},
        {"name": "x", "vendor": "Cisco", "approved_versions": ["1"], "device_type": "toaster"},
    ]
    for body in bad:
        r = await client.post("/api/v1/firmware/baselines", headers=admin_headers, json=body)
        assert r.status_code == 422, body
    ok = {"name": "x", "vendor": "Cisco", "approved_versions": ["1"]}
    assert (
        await client.post("/api/v1/firmware/baselines", headers=admin_headers, json=ok)
    ).status_code == 201
    assert (
        await client.post("/api/v1/firmware/baselines", headers=admin_headers, json=ok)
    ).status_code == 409

    for role in ("operator", "network-engineer"):
        await client.post(
            "/api/v1/auth/users",
            headers=admin_headers,
            json={"username": role, "password": "a-long-password-1", "role": role},
        )
    operator = await login(client, "operator", "a-long-password-1")
    engineer = await login(client, "network-engineer", "a-long-password-1")
    body = {"name": "y", "vendor": "Arista", "approved_versions": ["4.30.1F"]}
    assert (
        await client.post("/api/v1/firmware/baselines", headers=operator, json=body)
    ).status_code == 403
    assert (
        await client.post("/api/v1/firmware/baselines", headers=engineer, json=body)
    ).status_code == 201
    assert (await client.get("/api/v1/firmware/compliance", headers=operator)).status_code == 200
