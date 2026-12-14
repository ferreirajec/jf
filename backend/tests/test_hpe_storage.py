"""HPE storage inventory: Alletra 5000/6000 and Nimble through the NimbleOS REST API, and
Alletra MP B10000 / Alletra 9000 / Primera / 3PAR through the WSAPI, against
tests/hpesim.py."""

from app.compute.base import ComputeInventory, DatastoreInfo, HostInfo
from app.compute.service import store_compute
from app.db.session import SessionLocal
from app.models import Device, SanLogin
from app.storage.hpe_nimble import family
from app.storage.hpe_wsapi import model_name
from tests import hpesim
from tests.test_discovery import _credential, _device
from tests.test_storage import _discover_now

CRED = {
    "name": "hpe-monitor",
    "kind": "api",
    "username": hpesim.USERNAME,
    "password": hpesim.PASSWORD,
}
GiB = 1024**3
TiB = 1024**4


async def _hpe(client, headers, sim, platform, hostname, discover=True, cid=None) -> int:
    cid = cid or await _credential(client, headers, CRED)
    device = await _device(
        client,
        headers,
        hostname=hostname,
        vendor="HPE",
        device_type="storage",
        api_credential_id=cid,
        api_port=sim.port,
        api_platform=platform,
        api_verify_tls=False,
    )
    if discover:
        run = await _discover_now(device["id"])
        assert run.status == "success", run.error
    return device["id"]


def test_model_names():
    assert family("6030") == "Alletra 6000"
    assert family("5010") == "Alletra 5000"
    assert family("AF40") == family("HF20") == family("CS3000") == "Nimble"
    assert model_name("HPE_3PAR 8440") == "3PAR 8440"
    assert model_name("HPE Alletra 9080") == "Alletra 9080"
    assert model_name("HPE Alletra Storage MP B10240") == "Alletra Storage MP B10240"
    assert model_name("Primera 650") == "Primera 650"


async def test_nimble_discovery(client, admin_headers, nimble_sim):
    r = await client.get("/api/v1/devices/api-platforms", headers=admin_headers)
    assert {"hpe_nimble", "hpe_alletra"} <= set(r.json())

    device_id = await _hpe(client, admin_headers, nimble_sim, "hpe_nimble", "nimble-grp01")
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert d["status"] == "online"
    assert (d["vendor"], d["model"], d["firmware_version"], d["serial_number"]) == (
        "HPE",
        "Alletra 6000 6030",
        "6.1.2.200",
        "AF-208417",
    )
    r = await client.get(f"/api/v1/devices/{device_id}/discovery-runs", headers=admin_headers)
    assert r.json()[0]["plugin"] == "api_hpe_nimble"

    # Read only, paged two rows at a time, and the session closed at the end.
    reqs = nimble_sim.state.requests
    assert all(x.split()[0] == "GET" for x in reqs if "/v1/tokens" not in x)
    assert sum("/v1/volumes/detail" in x for x in reqs) == 2  # 4 volumes
    assert nimble_sim.state.closed == 1 and not nimble_sim.state.sessions

    s = (await client.get(f"/api/v1/storage/systems/{device_id}", headers=admin_headers)).json()
    assert (s["api_platform"], s["pool_count"], s["volume_count"], s["lun_count"]) == (
        "hpe_nimble",
        1,
        4,
        4,
    )
    (pool,) = s["pools"]
    assert (pool["name"], pool["node"], pool["size_bytes"], pool["used_bytes"]) == (
        "default",
        "nimble-a01",
        46 * TiB,
        12 * TiB,
    )
    (svm,) = s["svms"]
    assert (svm["name"], svm["protocols"]) == ("nimble-grp01", ["iscsi", "fcp"])
    ips = {i["address"]: i for i in svm["interfaces"] if i["kind"] == "ip"}
    # The discovery address and the controllers' data IPs; not the management ones.
    assert set(ips) == {"10.0.2.50", "10.0.2.51", "10.0.2.52"}
    assert (ips["10.0.2.52"]["node"], ips["10.0.2.52"]["port"]) == ("ctrl B", "tg1a")
    fc = {i["wwpn"]: i for i in svm["interfaces"] if i["kind"] == "fc"}
    assert len(fc) == 4
    assert fc["56:c9:ce:90:4e:b2:01:02"]["name"] == "B:fc2"

    vols = {v["name"]: v for v in s["volumes"]}
    assert vols["vmfs-prod01"]["size_bytes"] == 4096 * GiB
    assert vols["vmfs-prod01"]["used_bytes"] == 2900 * GiB
    assert vols["old-archive"]["state"] == "offline"
    luns = {x["name"]: x for x in s["luns"]}
    assert luns["vmfs-prod01"]["naa"] == "eui." + hpesim.NIMBLE_SERIALS["vmfs-prod01"]
    assert luns["csv-hyperv01"]["igroups"] == ["hv-backup", "hv-cluster"]
    assert luns["old-archive"]["igroups"] == []

    hw = (await client.get(f"/api/v1/devices/{device_id}/inventory", headers=admin_headers)).json()
    names = {i["name"]: i for i in hw}
    assert names["nimble-a01"]["description"] == "HPE Alletra 6000 AF6030-4P-46T"
    assert "nimble-a01 controller B" in names and "nimble-a01 shelf AF-208417-ES1" in names
    health = (await client.get(f"/api/v1/devices/{device_id}/health", headers=admin_headers)).json()
    sensors = {x["name"]: x["status"] for x in health["sensors"]}
    assert sensors["nimble-a01 ctrl A power-supply"] == "ok"
    assert sensors["nimble-a01 shelf AF-208417-ES1 fan"] == "warning"

    # Provisioning is ONTAP only for now.
    r = await client.post(
        "/api/v1/jobs/storage",
        headers=admin_headers,
        json={
            "device_id": device_id,
            "operation": "create-volume",
            "svm": "nimble-grp01",
            "name": "new01",
            "pool": "default",
            "size_gib": 10,
            "protocol": "iscsi",
            "igroup": "esx-cluster",
        },
    )
    assert r.status_code == 422 and "provisioning is not available" in r.text, r.text


async def test_wsapi_discovery(client, admin_headers, wsapi_sim):
    device_id = await _hpe(client, admin_headers, wsapi_sim, "hpe_alletra", "alletra-mp01")
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert (d["vendor"], d["model"], d["firmware_version"], d["serial_number"]) == (
        "HPE",
        "Alletra Storage MP B10240",
        "10.4.2",
        "CZ24050R7K",
    )
    reqs = wsapi_sim.state.requests
    assert all(x.split()[0] == "GET" for x in reqs if "/credentials" not in x)
    assert wsapi_sim.state.closed == 1 and not wsapi_sim.state.sessions

    s = (await client.get(f"/api/v1/storage/systems/{device_id}", headers=admin_headers)).json()
    # The CPGs share the system's free space: counted once in the totals.
    assert s["available_bytes"] == 50 * TiB
    assert s["used_bytes"] == 23 * TiB + 512 * 1024**2
    assert s["size_bytes"] == s["used_bytes"] + s["available_bytes"]
    pools = {p["name"]: p for p in s["pools"]}
    free = 50 * TiB
    assert pools["SSD_r6"]["used_bytes"] == 21 * TiB + 512 * 1024**2
    assert pools["SSD_r6"]["available_bytes"] == free
    assert pools["SSD_r1"]["state"] == "degraded"
    # The array's own volumes and the snapshots are left out.
    assert sorted(v["name"] for v in s["volumes"]) == ["vv-esx-prod01", "vv-esx-prod02", "vv-sql01"]
    luns = {x["name"]: x for x in s["luns"]}
    assert luns["vv-esx-prod01"]["naa"] == "naa.60002ac0000000000000001a0002a0b1"
    assert luns["vv-esx-prod01"]["igroups"] == ["esx01", "esx02"]
    (svm,) = s["svms"]
    assert svm["protocols"] == ["fcp", "iscsi"]
    fc = {i["wwpn"]: i for i in svm["interfaces"] if i["kind"] == "fc"}
    assert fc["21:11:00:02:ac:02:a0:b1"]["port"] == "1:2:1"
    assert fc["21:11:00:02:ac:02:a0:b1"]["node"] == "node 1"
    # Configured iSCSI host ports only: not the unconfigured one, the disk or RCIP ports.
    assert sorted(i["address"] for i in svm["interfaces"] if i["kind"] == "ip") == [
        "10.0.2.60",
        "10.0.2.61",
    ]
    health = (await client.get(f"/api/v1/devices/{device_id}/health", headers=admin_headers)).json()
    assert {x["name"]: x["status"] for x in health["sensors"]} == {"node 0": "ok", "node 1": "ok"}

    # A node goes down.
    wsapi_sim.state.node_down = True
    run = await _discover_now(device_id)
    assert run.status == "success", run.error
    health = (await client.get(f"/api/v1/devices/{device_id}/health", headers=admin_headers)).json()
    assert {x["name"]: x["status"] for x in health["sensors"]}["node 1"] == "critical"
    s = (await client.get(f"/api/v1/storage/systems/{device_id}", headers=admin_headers)).json()
    states = {i["port"]: i["state"] for i in s["svms"][0]["interfaces"]}
    assert states["1:2:1"] == "down" and states["0:2:1"] == "up"


async def test_hpe_errors(client, admin_headers, nimble_sim, wsapi_sim):
    cid = await _credential(
        client, admin_headers, {**CRED, "name": "hpe-bad", "password": "wrong-pass-0000"}
    )
    for sim, platform in ((nimble_sim, "hpe_nimble"), (wsapi_sim, "hpe_alletra")):
        device_id = await _hpe(
            client, admin_headers, sim, platform, f"bad-{platform}", discover=False, cid=cid
        )
        run = await _discover_now(device_id)
        assert run.status == "failed"
        assert "wrong-pass" not in (run.error or "")

    # A role that cannot see the FC ports: the rest is still collected.
    good = await _credential(client, admin_headers, CRED)
    nimble_sim.state.deny = {"fibre_channel_interfaces"}
    device_id = await _hpe(
        client, admin_headers, nimble_sim, "hpe_nimble", "nimble-limited", cid=good
    )
    s = (await client.get(f"/api/v1/storage/systems/{device_id}", headers=admin_headers)).json()
    assert s["volume_count"] == 4
    assert not any(i["kind"] == "fc" for i in s["svms"][0]["interfaces"])
    # The pools cannot be read: the discovery fails.
    wsapi_sim.state.deny = {"cpgs"}
    device_id = await _hpe(
        client, admin_headers, wsapi_sim, "hpe_alletra", "alletra-limited", False, good
    )
    run = await _discover_now(device_id)
    assert run.status == "failed" and "cpgs" in run.error and "role" in run.error


async def test_hpe_datastores_and_san(client, admin_headers, nimble_sim, wsapi_sim):
    """Datastores matched to HPE volumes: vSphere's eui./naa. ids and the bare hex id of a
    Hyper-V disk; array FC ports recognised behind the SAN switch's target logins."""
    cid = await _credential(client, admin_headers, CRED)
    nimble = await _hpe(client, admin_headers, nimble_sim, "hpe_nimble", "nimble-grp01", cid=cid)
    alletra = await _hpe(client, admin_headers, wsapi_sim, "hpe_alletra", "alletra-mp01", cid=cid)
    manager = await _device(
        client,
        admin_headers,
        hostname="vcenter-prod",
        management_ip="10.10.0.5",
        vendor="VMware",
        device_type="hypervisor",
        api_platform="vmware_vcenter",
    )
    mds = await _device(
        client, admin_headers, hostname="mds-a", management_ip="10.0.0.21", device_type="san-switch"
    )
    serial = hpesim.NIMBLE_SERIALS
    inventory = ComputeInventory(
        hosts=[HostInfo(name="esx01.lab.local")],
        datastores=[
            DatastoreInfo(
                name="ds-nimble01", kind="VMFS", devices=[f"eui.{serial['vmfs-prod01']}"]
            ),
            # Hyper-V gives the bare id (norm_naa makes it naa.<id>)
            DatastoreInfo(name="csv01", kind="CSV", devices=[serial["csv-hyperv01"].upper()]),
            DatastoreInfo(
                name="ds-alletra01",
                kind="VMFS",
                devices=["naa." + hpesim.WWNS["vv-esx-prod01"]],
            ),
        ],
    )
    async with SessionLocal() as db:
        await store_compute(db, await db.get(Device, manager["id"]), inventory)
        db.add_all(
            [
                SanLogin(
                    device_id=mds["id"],
                    port="fc1/9",
                    wwpn="56:c9:ce:90:4e:b2:00:01",
                    vsan=10,
                    kind="target",
                ),
                SanLogin(
                    device_id=mds["id"],
                    port="fc1/10",
                    wwpn="21:01:00:02:ac:02:a0:b1",
                    vsan=10,
                    kind="target",
                ),
            ]
        )
        await db.commit()

    r = await client.get("/api/v1/compute/connections?kind=storage", headers=admin_headers)
    rows = {c["source"]: c for c in r.json()}
    assert rows["ds-nimble01"]["status"] == "matched"
    assert rows["ds-nimble01"]["target_device_id"] == nimble
    assert rows["ds-nimble01"]["target_name"] == "nimble-grp01"
    assert rows["csv01"]["target_device_id"] == nimble
    assert rows["ds-alletra01"]["target_device_id"] == alletra

    dc = (await client.get("/api/v1/topology/datacenter", headers=admin_headers)).json()
    ids = {n["label"]: n["id"] for n in dc["nodes"]}
    fc = {
        frozenset((e["source"], e["target"])): e
        for e in dc["edges"]
        if e["kind"] == "fc" and ids["mds-a"] in (e["source"], e["target"])
    }
    (lk,) = fc[frozenset((ids["mds-a"], ids["nimble-grp01"]))]["links"]
    assert "ctrl A fc1" in (lk["source_port"], lk["target_port"])
    assert "LIF" not in (lk["detail"] or "")
    (lk,) = fc[frozenset((ids["mds-a"], ids["alletra-mp01"]))]["links"]
    assert "node 0 0:2:1" in (lk["source_port"], lk["target_port"])
