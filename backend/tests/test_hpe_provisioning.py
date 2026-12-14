"""Volume provisioning on HPE arrays, as jobs: Alletra 5000/6000 and Nimble through the
NimbleOS REST API, Alletra MP / 9000 / Primera / 3PAR through the WSAPI, against
tests/hpesim.py. Thin block volumes, exported over iSCSI or FC; grown, never shrunk."""

# ruff: noqa: F811 - the fixtures imported from test_storage are used as arguments
import pytest

from app.jobs import service
from tests.test_hpe_storage import _hpe
from tests.test_storage import _get, _job, _run, queued_jobs, users  # noqa: F401 - fixtures

GiB = 1024**3
MiB = 1024**2
ESX = ["iqn.1998-01.com.vmware:esx01", "iqn.1998-01.com.vmware:esx02"]


@pytest.fixture
def no_approval(monkeypatch):
    monkeypatch.setattr(service.get_settings(), "job_require_approval", False)


async def _target(client, headers, job_id) -> dict:
    (target,) = (await _get(client, headers, job_id))["targets"]
    return target


async def _system(client, headers, device_id) -> dict:
    r = await client.get(f"/api/v1/storage/systems/{device_id}", headers=headers)
    return r.json()


# --- NimbleOS ------------------------------------------------------------------------------

NIMBLE = {
    "operation": "create-volume",
    "svm": "nimble-grp01",
    "name": "app-db01",
    "pool": "default",
    "size_gib": 500,
    "protocol": "iscsi",
    "initiators": ESX,
}


async def test_nimble_validation(client, users, nimble_sim, queued_jobs):
    h = users["stor"]
    device_id = await _hpe(client, users["admin"], nimble_sim, "hpe_nimble", "nimble-grp01")
    for change, expect, message in [
        ({"name": "app_db01"}, 422, "Volume names: letters, digits, '-'"),
        ({"name": "vmfs-prod01"}, 409, "already exists on System nimble-grp01"),
        ({"svm": "other"}, 422, "System other not found"),
        ({"pool": "fast"}, 422, "Pool fast not found"),
        ({"size_gib": 40_000}, 422, "Pool default has 34.0 TiB free"),
        ({"protocol": "nfs"}, 422, "NFS volumes cannot be provisioned on nimble-grp01"),
        ({"initiators": []}, 422, "List the iSCSI initiators"),
        ({"protocol": "fc"}, 422, "is not a Fibre Channel WWPN"),
        ({"initiators": ["host01"]}, 422, "is not an iSCSI name"),
    ]:
        r = await client.post(
            "/api/v1/jobs/storage", headers=h, json={"device_id": device_id, **NIMBLE, **change}
        )
        assert r.status_code == expect, (change, r.text)
        assert message in r.text, (change, r.text)

    for body, message in [
        ({"name": "vmfs-prod02", "size_gib": 1024}, "can grow but not shrink"),
        ({"name": "nope", "size_gib": 1024}, "Volume nope not found on System nimble-grp01"),
    ]:
        r = await client.post(
            "/api/v1/jobs/storage",
            headers=h,
            json={
                "device_id": device_id,
                "operation": "resize-volume",
                "svm": "nimble-grp01",
                **body,
            },
        )
        assert r.status_code in (404, 422) and message in r.text, r.text
    assert not nimble_sim.state.writes


async def test_nimble_create_grow_delete(client, users, nimble_sim, queued_jobs, no_approval):
    h = users["stor"]
    device_id = await _hpe(client, users["admin"], nimble_sim, "hpe_nimble", "nimble-grp01")

    # A dry run checks and changes nothing.
    job = await _job(client, h, device_id, **NIMBLE, dry_run=True)
    assert await _run(job["id"]) == "succeeded"
    target = await _target(client, h, job["id"])
    assert target["message"] == (
        "pre-checks passed: would create volume app-db01 (500 GiB) in pool default, "
        f"ISCSI access for {', '.join(ESX)}; pool default: 26% used, 34.0 TiB free "
        "(thin provisioned)"
    )
    assert not nimble_sim.state.writes

    job = await _job(client, h, device_id, **NIMBLE)
    assert job["name"] == "Create volume app-db01 (500 GiB) in nimble-grp01 on nimble-grp01"
    assert await _run(job["id"]) == "succeeded"
    target = await _target(client, h, job["id"])
    assert target["message"].startswith("created volume app-db01 (500 GiB) in pool default")
    assert "Discovery after the change: success" in target["log"]
    assert nimble_sim.state.writes == [
        "POST /v1/volumes",
        "POST /v1/initiator_groups",
        "POST /v1/access_control_records",
    ]
    data = nimble_sim.state.data
    volume = next(v for v in data["volumes"] if v["name"] == "app-db01")
    assert volume["size"] == 500 * 1024 and volume["pool_name"] == "default"
    group = next(g for g in data["initiator_groups"] if g["name"] == "app-db01-ig")
    assert [i["iqn"] for i in group["iscsi_initiators"]] == ESX
    assert group["access_protocol"] == "iscsi"
    s = await _system(client, h, device_id)
    lun = next(x for x in s["luns"] if x["name"] == "app-db01")
    assert lun["igroups"] == ["app-db01-ig"]
    assert lun["naa"] == "eui." + volume["serial_number"]

    # Grow.
    nimble_sim.state.requests.clear()
    body = {"operation": "resize-volume", "svm": "nimble-grp01", "name": "app-db01"}
    job = await _job(client, h, device_id, **body, size_gib=800)
    assert await _run(job["id"]) == "succeeded"
    assert (await _target(client, h, job["id"]))["message"] == (
        "resized volume app-db01 from 500 GiB to 800 GiB"
    )
    assert volume["size"] == 800 * 1024
    assert nimble_sim.state.writes == [f"PUT /v1/volumes/{volume['id']}"]

    # Delete: unmapped, taken offline, deleted; then its initiator group, now unused.
    nimble_sim.state.requests.clear()
    job = await _job(client, h, device_id, operation="delete-volume", svm="nimble-grp01",
                     name="app-db01")  # fmt: skip
    assert await _run(job["id"]) == "succeeded"
    assert (await _target(client, h, job["id"]))["message"] == (
        "deleted volume app-db01, exported to app-db01-ig"
    )
    writes = [w.split("/0")[0] for w in nimble_sim.state.writes]
    assert writes == [
        "DELETE /v1/access_control_records",
        "PUT /v1/volumes",
        "DELETE /v1/volumes",
        "DELETE /v1/initiator_groups",
    ]
    assert not any(v["name"] == "app-db01" for v in data["volumes"])
    assert not any(g["name"] == "app-db01-ig" for g in data["initiator_groups"])

    # A volume exported to a group DCM did not create: the group stays.
    job = await _job(client, h, device_id, operation="delete-volume", svm="nimble-grp01",
                     name="vmfs-prod02")  # fmt: skip
    assert await _run(job["id"]) == "succeeded"
    assert any(g["name"] == "esx-cluster" for g in data["initiator_groups"])
    s = await _system(client, h, device_id)
    assert "vmfs-prod02" not in {v["name"] for v in s["volumes"]}


async def test_nimble_fc_and_failures(client, users, nimble_sim, queued_jobs, no_approval):
    h = users["stor"]
    device_id = await _hpe(client, users["admin"], nimble_sim, "hpe_nimble", "nimble-grp01")
    fc = {**NIMBLE, "name": "sql-log", "protocol": "fc", "initiators": ["10000090FA1B2C3E"]}
    job = await _job(client, h, device_id, **fc)
    assert await _run(job["id"]) == "succeeded"
    group = next(g for g in nimble_sim.state.data["initiator_groups"] if g["name"] == "sql-log-ig")
    assert group["fc_initiators"] == [{"wwpn": "10:00:00:90:fa:1b:2c:3e"}]
    assert group["access_protocol"] == "fc"

    # The array fails half way: the job fails and the inventory is refreshed.
    nimble_sim.state.fail = {"POST /v1/access_control_records"}
    job = await _job(client, h, device_id, **{**NIMBLE, "name": "half-done"})
    assert await _run(job["id"]) == "failed"
    target = await _target(client, h, job["id"])
    assert "Internal error (simulated)" in target["message"]
    assert target["step"] == "map volume"
    assert "Discovery after the change: success" in target["log"]
    s = await _system(client, h, device_id)
    assert "half-done" in {v["name"] for v in s["volumes"]}  # created, not mapped

    # A pool past the limit takes no new volume, however small.
    nimble_sim.state.fail = set()
    pool = nimble_sim.state.data["pools"][0]
    pool["usage"] = int(pool["capacity"] * 0.95)
    nimble_sim.state.requests.clear()
    job = await _job(client, h, device_id, **{**NIMBLE, "name": "too-full", "size_gib": 10})
    assert await _run(job["id"]) == "failed"
    target = await _target(client, h, job["id"])
    assert target["message"] == "pool default is 95% full (limit 90%)"
    assert target["step"] == "pre-checks"
    assert not nimble_sim.state.writes

    # Volumes with snapshots are not deleted.
    pool["usage"] = 0
    next(v for v in nimble_sim.state.data["volumes"] if v["name"] == "sql-log")["num_snaps"] = 2
    job = await _job(client, h, device_id, operation="delete-volume", svm="nimble-grp01",
                     name="sql-log")  # fmt: skip
    assert await _run(job["id"]) == "failed"
    assert "has 2 snapshot(s)" in (await _target(client, h, job["id"]))["message"]


# --- WSAPI ---------------------------------------------------------------------------------

WSAPI = {
    "operation": "create-volume",
    "svm": "alletra-mp01",
    "name": "vv-app01",
    "pool": "SSD_r6",
    "size_gib": 100,
    "protocol": "fc",
    # esx01's WWPN, and one the array does not know yet
    "initiators": ["21:00:f4:e9:d4:a1:b2:c3", "10:00:00:90:fa:aa:bb:01"],
}


async def test_wsapi_create_grow_delete(client, users, wsapi_sim, queued_jobs, no_approval):
    h = users["stor"]
    device_id = await _hpe(client, users["admin"], wsapi_sim, "hpe_alletra", "alletra-mp01")
    for change, message in [
        ({"name": "vv-" + "x" * 29}, "Volume names: letters, digits, '.', '-' and '_', up to 31"),
        ({"pool": "FC_r5"}, "CPG FC_r5 not found"),
        ({"protocol": "nfs"}, "NFS volumes cannot be provisioned"),
    ]:
        r = await client.post(
            "/api/v1/jobs/storage", headers=h, json={"device_id": device_id, **WSAPI, **change}
        )
        assert r.status_code == 422 and message in r.text, (change, r.text)

    job = await _job(client, h, device_id, **WSAPI)
    assert await _run(job["id"]) == "succeeded"
    target = await _target(client, h, job["id"])
    assert target["message"] == (
        "created volume vv-app01 (100 GiB) in CPG SSD_r6, exported to esx01, "
        "new host dcm-vv-app01 (10:00:00:90:fa:aa:bb:01)"
    )
    assert (
        "Pre-checks passed. the system: 32% used, 50.0 TiB free (thin provisioned)"
        in (target["log"])
    )
    assert wsapi_sim.state.writes == [
        "POST /api/v1/volumes",
        "POST /api/v1/hosts",
        "POST /api/v1/vluns",
        "POST /api/v1/vluns",
    ]
    data = wsapi_sim.state.data
    volume = next(v for v in data["volumes"] if v["name"] == "vv-app01")
    assert (volume["sizeMiB"], volume["userCPG"]) == (100 * 1024, "SSD_r6")
    host = next(x for x in data["hosts"] if x["name"] == "dcm-vv-app01")
    assert host["FCPaths"] == [{"wwn": "10000090FAAABB01"}]
    s = await _system(client, h, device_id)
    lun = next(x for x in s["luns"] if x["name"] == "vv-app01")
    assert lun["igroups"] == ["dcm-vv-app01", "esx01"]
    assert lun["naa"] == "naa." + volume["wwn"].lower()

    # Grow by the difference (the WSAPI's GROW_VOLUME action).
    wsapi_sim.state.requests.clear()
    body = {"operation": "resize-volume", "svm": "alletra-mp01", "name": "vv-app01"}
    r = await client.post(
        "/api/v1/jobs/storage", headers=h, json={"device_id": device_id, **body, "size_gib": 50}
    )
    assert r.status_code == 422 and "can grow but not shrink" in r.text
    job = await _job(client, h, device_id, **body, size_gib=150)
    assert await _run(job["id"]) == "succeeded"
    assert volume["sizeMiB"] == 150 * 1024
    assert wsapi_sim.state.writes == ["PUT /api/v1/volumes/vv-app01"]

    # Delete: unexported from both hosts, deleted, the host DCM created removed.
    wsapi_sim.state.requests.clear()
    job = await _job(client, h, device_id, operation="delete-volume", svm="alletra-mp01",
                     name="vv-app01")  # fmt: skip
    assert await _run(job["id"]) == "succeeded"
    assert (await _target(client, h, job["id"]))["message"] == (
        "deleted volume vv-app01, exported to dcm-vv-app01, esx01"
    )
    writes = wsapi_sim.state.writes
    assert sorted(writes[:2]) == [
        "DELETE /api/v1/vluns/vv-app01,0,dcm-vv-app01",
        "DELETE /api/v1/vluns/vv-app01,0,esx01",
    ]
    assert writes[2:] == ["DELETE /api/v1/volumes/vv-app01", "DELETE /api/v1/hosts/dcm-vv-app01"]
    assert {x["name"] for x in data["hosts"]} == {"esx01", "esx02", "sql-host"}


async def test_wsapi_existing_hosts_and_refusals(
    client, users, wsapi_sim, queued_jobs, no_approval
):
    h = users["stor"]
    device_id = await _hpe(client, users["admin"], wsapi_sim, "hpe_alletra", "alletra-mp01")
    # Every initiator belongs to a known host: no host is created.
    iscsi = {**WSAPI, "name": "vv-web01", "protocol": "iscsi", "initiators": ESX}
    job = await _job(client, h, device_id, **iscsi)
    assert await _run(job["id"]) == "succeeded"
    writes = wsapi_sim.state.writes
    assert writes == ["POST /api/v1/volumes", "POST /api/v1/vluns", "POST /api/v1/vluns"]
    vluns = [v for v in wsapi_sim.state.data["vluns"] if v["volumeName"] == "vv-web01"]
    assert {(v["hostname"], v["lun"]) for v in vluns} == {("esx01", 0), ("esx02", 0)}

    # A volume with snapshots is refused before anything changes.
    wsapi_sim.state.requests.clear()
    job = await _job(client, h, device_id, operation="delete-volume", svm="alletra-mp01",
                     name="vv-sql01")  # fmt: skip
    assert await _run(job["id"]) == "failed"
    target = await _target(client, h, job["id"])
    assert target["message"] == (
        "volume vv-sql01 has 1 snapshot(s) (vv-sql01.snap1); delete them on the array first"
    )
    assert not wsapi_sim.state.writes
    assert any(v["volumeName"] == "vv-sql01" for v in wsapi_sim.state.data["vluns"])


async def test_wsapi_room_is_what_the_page_shows(
    client, users, wsapi_sim, queued_jobs, no_approval
):
    """CPGs share the system's free space: the job checks the system's usage as the CPGs'
    use over that use and the free space, the same figure the Storage page shows."""
    h = users["stor"]
    device_id = await _hpe(client, users["admin"], wsapi_sim, "hpe_alletra", "alletra-mp01")
    s = await _system(client, h, device_id)
    shown = 100 * s["used_bytes"] / s["size_bytes"]
    assert round(shown, 1) == 31.5  # 23 TiB used by the CPGs, 50 TiB free

    # 2 TiB free: 23 / 25 = 92 %, past the limit; nothing is written.
    wsapi_sim.state.data["capacity"]["allCapacity"]["freeMiB"] = 2 * 1024 * 1024
    wsapi_sim.state.requests.clear()
    job = await _job(client, h, device_id, **{**WSAPI, "name": "vv-full", "size_gib": 10})
    assert await _run(job["id"]) == "failed"
    target = await _target(client, h, job["id"])
    assert target["message"] == "the system is 92% full (limit 90%)"
    assert target["step"] == "pre-checks"
    assert not wsapi_sim.state.writes
