from sqlalchemy import update

from app.db.session import SessionLocal
from app.models import Device
from tests.test_discovery import SIM, _credential, _device, _discover


async def _discovered_device(client, headers, snmp_agent, queued_runs) -> int:
    cid = await _credential(client, headers, {"name": "v2c", "kind": "snmp-v2c", "community": SIM})
    device = await _device(client, headers, credential_id=cid, snmp_port=snmp_agent)
    assert (await _discover(client, headers, device["id"], queued_runs))["status"] == "success"
    return device["id"]


async def test_physical_inventory(client, admin_headers, snmp_agent, queued_runs):
    did = await _discovered_device(client, admin_headers, snmp_agent, queued_runs)
    items = (await client.get(f"/api/v1/devices/{did}/inventory", headers=admin_headers)).json()
    assert [(i["category"], i["model"], i["serial_number"]) for i in items] == [
        ("chassis", "WS-C3750X-48P-S", "FOC1234X0AB"),
        ("module", "C3KX-NM-10G", "FOC9999Z9ZZ"),
        ("power-supply", "C3KX-PWR-1100WAC", "LIT1111A1AA"),
        ("power-supply", "C3KX-PWR-1100WAC", "LIT2222B2BB"),
        ("fan", "C3KX-FAN-23CFM", None),
        ("fan", "C3KX-FAN-23CFM", None),
        ("transceiver", "SFP-10G-SR", "AVD1234567A"),
        ("transceiver", "SFP-10G-LR", "ECL9876543B"),
    ]
    sr = items[6]
    assert sr["port"] == "Te1/1/1"
    assert sr["manufacturer"] == "CISCO-FINISAR"
    assert sr["hardware_rev"] == "V03"
    assert sr["is_fru"] is True
    assert items[0]["is_fru"] is False
    assert items[0]["software_rev"] == "15.2(4)E10"

    # Rediscovery replaces the inventory rather than adding to it.
    await _discover(client, admin_headers, did, queued_runs)
    items = (await client.get(f"/api/v1/devices/{did}/inventory", headers=admin_headers)).json()
    assert len(items) == 8


async def test_firmware_history(client, admin_headers, snmp_agent, queued_runs):
    did = await _discovered_device(client, admin_headers, snmp_agent, queued_runs)
    fw = (await client.get(f"/api/v1/devices/{did}/firmware", headers=admin_headers)).json()
    assert [(h["previous_version"], h["new_version"]) for h in fw["history"]] == [
        (None, "15.2(4)E10")
    ]

    # Same version again: no new entry.
    await _discover(client, admin_headers, did, queued_runs)
    fw = (await client.get(f"/api/v1/devices/{did}/firmware", headers=admin_headers)).json()
    assert len(fw["history"]) == 1

    # Pretend the device ran an older release before: the upgrade is recorded.
    async with SessionLocal() as db:
        await db.execute(
            update(Device).where(Device.id == did).values(firmware_version="15.2(4)E9")
        )
        await db.commit()
    await _discover(client, admin_headers, did, queued_runs)
    fw = (await client.get(f"/api/v1/devices/{did}/firmware", headers=admin_headers)).json()
    assert [(h["previous_version"], h["new_version"]) for h in fw["history"]] == [
        ("15.2(4)E9", "15.2(4)E10"),
        (None, "15.2(4)E10"),
    ]


async def test_inventory_of_unknown_device(client, admin_headers):
    assert (
        await client.get("/api/v1/devices/999/inventory", headers=admin_headers)
    ).status_code == 404
    assert (
        await client.get("/api/v1/devices/999/firmware", headers=admin_headers)
    ).status_code == 404
