import pytest
from sqlalchemy import update

from app.db.session import SessionLocal
from app.discovery.service import run_discovery
from app.jobs import service
from app.models import Job
from app.storage import ontap
from tests import ontapsim
from tests.conftest import login
from tests.test_discovery import _credential, _device

API_CRED = {
    "name": "ontap-api",
    "kind": "api",
    "username": ontapsim.USERNAME,
    "password": ontapsim.PASSWORD,
}
GIB = 1024**3
TIB = 1024 * GIB


@pytest.fixture
def queued_jobs(monkeypatch):
    from app.jobs import queue

    jobs: list[int] = []
    monkeypatch.setattr(queue, "enqueue_job", jobs.append)
    return jobs


@pytest.fixture
async def users(client, admin_headers):
    headers = {"admin": admin_headers}
    for key, name, role in [
        ("stor", "stor", "storage-engineer"),
        ("op", "oper", "operator"),
        ("view", "view", "viewer"),
    ]:
        r = await client.post(
            "/api/v1/auth/users",
            headers=admin_headers,
            json={"username": name, "password": "Blue-heron-4417", "role": role},
        )
        assert r.status_code == 201, r.text
        headers[key] = await login(client, name, "Blue-heron-4417")
    return headers


async def _array(client, headers, sim, discover=True, cid=None, **extra) -> int:
    cid = cid or await _credential(client, headers, API_CRED)
    device = await _device(
        client,
        headers,
        **{"hostname": "ontap-lab", **extra},
        device_type="storage",
        api_credential_id=cid,
        api_port=sim.port,
        api_platform="netapp_ontap",
        api_verify_tls=False,
    )
    if discover:
        run = await _discover_now(device["id"])
        assert run.status == "success", run.error
    return device["id"]


async def _discover_now(device_id: int):
    from app.models import DiscoveryRun

    async with SessionLocal() as db:
        run = DiscoveryRun(device_id=device_id, trigger="manual", status="pending")
        db.add(run)
        await db.commit()
        return await run_discovery(db, run.id)


async def _job(client, headers, device_id, expect=201, **body):
    r = await client.post(
        "/api/v1/jobs/storage", headers=headers, json={"device_id": device_id, **body}
    )
    assert r.status_code == expect, r.text
    return r.json()


async def _run(job_id: int) -> str | None:
    return await service.run_job(SessionLocal, job_id)


async def _get(client, headers, job_id):
    r = await client.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _approve(client, headers, job_id):
    r = await client.post(f"/api/v1/jobs/{job_id}/approve", headers=headers, json={})
    assert r.status_code == 200, r.text
    return r.json()


def _changes(sim) -> list[str]:
    return [r for r in sim.state.requests if not r.startswith("GET")]


NFS = {
    "operation": "create-volume",
    "svm": "svm_nfs",
    "name": "app01",
    "pool": "aggr1_n1",
    "size_gib": 500,
    "protocol": "nfs",
    "nfs_clients": ["10.20.0.0/24", "10.20.1.15"],
}
ISCSI = {
    "operation": "create-volume",
    "svm": "svm_san",
    "name": "db01",
    "pool": "aggr1_n1",
    "size_gib": 200,
    "protocol": "iscsi",
    "initiators": ["iqn.1994-05.com.redhat:db01"],
    "lun_size_gib": 150,
}


# --- credentials and devices ---------------------------------------------------------------


async def test_api_credential_and_device_fields(client, admin_headers):
    r = await client.post(
        "/api/v1/credentials", headers=admin_headers, json={**API_CRED, "password": None}
    )
    assert r.status_code == 422
    cid = await _credential(client, admin_headers, API_CRED)
    r = await client.get(f"/api/v1/credentials/{cid}", headers=admin_headers)
    assert r.json()["kind"] == "api"
    assert "netapp123!" not in r.text
    assert r.json()["secret_fields"] == ["password"]

    r = await client.get("/api/v1/devices/api-platforms", headers=admin_headers)
    assert r.json() == [
        "netapp_ontap",
        "hpe_nimble",
        "hpe_alletra",
        "vmware_vcenter",
        "microsoft_hyperv",
        "hpe_morpheus",
        "hpe_simplivity",
    ]

    ssh = await _credential(
        client, admin_headers, {"name": "s", "kind": "ssh", "username": "u", "password": "p"}
    )
    r = await client.post(
        "/api/v1/devices",
        headers=admin_headers,
        json={
            "hostname": "a",
            "management_ip": "10.0.0.9",
            "vendor": "NetApp",
            "device_type": "storage",
            "api_credential_id": ssh,
        },
    )
    assert r.status_code == 422
    assert "an API credential" in r.text
    r = await client.post(
        "/api/v1/devices",
        headers=admin_headers,
        json={
            "hostname": "a",
            "management_ip": "10.0.0.9",
            "vendor": "NetApp",
            "device_type": "storage",
            "api_platform": "emc_unity",
        },
    )
    assert r.status_code == 422
    device = await _device(
        client, admin_headers, hostname="arr", api_credential_id=cid, api_port=8443
    )
    assert device["api_credential_id"] == cid
    assert device["api_port"] == 8443
    assert device["api_verify_tls"] is True

    r = await client.get("/api/v1/credentials", headers=admin_headers)
    api = next(c for c in r.json() if c["id"] == cid)
    assert api["device_count"] == 1
    r = await client.delete(f"/api/v1/credentials/{cid}", headers=admin_headers)
    assert r.status_code == 409


# --- discovery ----------------------------------------------------------------------------


async def test_discovery_over_the_api(client, admin_headers, ontap_sim):
    device_id = await _array(client, admin_headers, ontap_sim)
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert d["status"] == "online"
    assert d["vendor"] == "NetApp"
    assert d["model"] == "AFF-A250"
    assert d["firmware_version"] == "9.14.1P3"
    assert d["sys_name"] == "ontap-lab"
    assert d["serial_number"] == "721948000121"

    r = await client.get(f"/api/v1/devices/{device_id}/discovery-runs", headers=admin_headers)
    assert r.json()[0]["plugin"] == "api_netapp_ontap"

    r = await client.get(f"/api/v1/storage/systems/{device_id}", headers=admin_headers)
    s = r.json()
    assert [p["name"] for p in s["pools"]] == ["aggr1_n1", "aggr1_n2"]
    assert s["size_bytes"] == 40 * TIB
    assert s["used_bytes"] == int(24.5 * TIB)
    assert {v["name"]: v["protocols"] for v in s["svms"]} == {
        "svm_nfs": ["nfs", "cifs"],
        "svm_old": ["nfs"],
        "svm_san": ["iscsi", "fcp"],
    }
    # The SVMs' data interfaces: which address serves which protocol, on which port.
    lifs = {i["name"]: i for v in s["svms"] for i in v["interfaces"]}
    assert set(lifs) == {
        "nfs_lif1",
        "nfs_lif2",
        "iscsi_n1_a",
        "iscsi_n1_b",
        "iscsi_n2_a",
        "iscsi_n2_b",
    }
    assert lifs["iscsi_n1_a"] | {"node": None} == {
        "name": "iscsi_n1_a",
        "kind": "ip",
        "address": "10.0.2.11",
        "wwpn": None,
        "protocols": ["iscsi"],
        "node": None,
        "port": "e0d",
        "state": "up",
    }
    assert lifs["nfs_lif1"]["protocols"] == ["nfs", "cifs"]
    assert s["volume_count"] == 6
    assert s["provisioned_bytes"] == 7 * TIB  # root volumes left out
    vols = {v["name"]: v for v in s["volumes"]}
    assert vols["svm_nfs_root"]["is_svm_root"] is True
    assert vols["home"]["nas_path"] == "/home"
    assert vols["home"]["export_policy"] == "default"
    assert vols["sql_data"]["lun_count"] == 1
    assert s["luns"] == [
        {
            "name": "/vol/sql_data/lun0",
            "state": "online",
            "svm": "svm_san",
            "volume": "sql_data",
            "size_bytes": 600 * GIB,
            "os_type": "windows",
            "igroups": ["sql_hosts"],
            "naa": None,  # ONTAP: derived from the serial number
        }
    ]
    r = await client.get("/api/v1/storage/summary", headers=admin_headers)
    summary = r.json()
    assert len(summary["systems"]) == 1
    assert summary["volume_count"] == 6
    assert summary["lun_count"] == 1
    assert summary["max_pool_usage_percent"] == 90

    r = await client.get("/api/v1/storage/volumes?search=DS0", headers=admin_headers)
    assert [v["name"] for v in r.json()] == ["vm_ds01"]
    assert r.json()[0]["hostname"] == "ontap-lab"


async def test_discovery_errors(client, admin_headers, ontap_sim):
    bad = await _credential(client, admin_headers, {**API_CRED, "name": "bad", "password": "x"})
    device = await _device(
        client,
        admin_headers,
        hostname="arr",
        api_credential_id=bad,
        api_port=ontap_sim.port,
        api_verify_tls=False,
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert run.error.startswith("API: ")
    assert "credentials" in run.error.lower() or "401" in run.error

    # The simulator's certificate is self-signed: verification is on by default.
    good = await _credential(client, admin_headers, API_CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="arr2",
        api_credential_id=good,
        api_port=ontap_sim.port,
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert "certificate" in run.error.lower()


# --- provisioning: validation ---------------------------------------------------------------


async def test_create_validation(client, users, ontap_sim, queued_jobs):
    h = users["op"]
    device_id = await _array(client, users["admin"], ontap_sim)
    await _job(client, users["view"], device_id, 403, **NFS)
    for change, expect, message in [
        ({"svm": "nope"}, 422, "SVM nope not found"),
        ({"svm": "svm_old"}, 422, "SVM svm_old is stopped"),
        ({"name": "home"}, 409, "already exists"),
        ({"name": "9bad-name"}, 422, "Volume names"),
        ({"pool": "aggr9"}, 422, "Aggregate aggr9 not found"),
        ({"size_gib": 50_000}, 422, "free"),
        ({"svm": "svm_san"}, 422, "NFS is not enabled"),
        ({"nfs_clients": []}, 422, "NFS clients"),
        ({"nfs_clients": ["not-an-ip"]}, 422, "not an IP"),
        ({"pool": None}, 422, "aggregate and a size"),
    ]:
        r = await client.post(
            "/api/v1/jobs/storage", headers=h, json={"device_id": device_id, **NFS, **change}
        )
        assert r.status_code == expect, (change, r.text)
        assert message in r.text, (change, r.text)
    for change, message in [
        ({"initiators": []}, "iSCSI initiators"),
        ({"initiators": ["host01"]}, "not an iSCSI name"),
        ({"lun_size_gib": 300}, "larger than its volume"),
        ({"os_type": "dos"}, "must be one of"),
    ]:
        r = await client.post(
            "/api/v1/jobs/storage", headers=h, json={"device_id": device_id, **ISCSI, **change}
        )
        assert r.status_code == 422, (change, r.text)
        assert message in r.text, (change, r.text)

    base = {"svm": "svm_nfs", "name": "home"}
    for body, expect, message in [
        ({"operation": "delete-volume", "svm": "svm_nfs", "name": "svm_nfs_root"}, 422, "root"),
        ({"operation": "delete-volume", "svm": "svm_nfs", "name": "gone"}, 404, "not found"),
        ({"operation": "resize-volume", **base, "size_gib": 1000}, 422, "cannot shrink"),
        ({"operation": "resize-volume", **base, "size_gib": 2048}, 422, "already"),
        ({"operation": "resize-volume", **base}, 422, "new size"),
    ]:
        r = await client.post(
            "/api/v1/jobs/storage", headers=h, json={"device_id": device_id, **body}
        )
        assert r.status_code == expect, (body, r.text)
        assert message in r.text, (body, r.text)

    # Without a discovery there is nothing to check against.
    cid = (await client.get(f"/api/v1/devices/{device_id}", headers=h)).json()["api_credential_id"]
    other = await _array(client, users["admin"], ontap_sim, discover=False, cid=cid, hostname="x2")
    r = await client.post("/api/v1/jobs/storage", headers=h, json={"device_id": other, **NFS})
    assert r.status_code == 422
    assert "run a discovery first" in r.text

    job = await _job(client, h, device_id, **NFS)
    assert job["status"] == "pending-approval"
    assert job["kind"] == "storage-provision"
    assert job["name"] == "Create volume app01 (500 GiB) in svm_nfs on ontap-lab"
    assert job["params"]["size_bytes"] == 500 * GIB
    assert job["params"]["nfs_clients"] == ["10.20.0.0/24", "10.20.1.15/32"]
    r = await client.post("/api/v1/jobs/storage", headers=h, json={"device_id": device_id, **NFS})
    assert r.status_code == 409
    assert f"active job {job['id']}" in r.text
    r = await client.get("/api/v1/storage/volumes", headers=h)
    assert all(v["busy_job_id"] is None for v in r.json())  # app01 does not exist yet
    assert queued_jobs == []
    assert _changes(ontap_sim) == []


# --- provisioning: running ------------------------------------------------------------------


async def test_create_nfs_volume_with_approval(client, users, ontap_sim, queued_jobs):
    device_id = await _array(client, users["admin"], ontap_sim)
    job = await _job(client, users["op"], device_id, **NFS)
    r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["op"], json={})
    assert r.status_code == 403
    job = await _approve(client, users["stor"], job["id"])
    assert job["status"] == "queued"
    assert queued_jobs == [job["id"]]

    assert await _run(job["id"]) == "succeeded"
    job = await _get(client, users["op"], job["id"])
    (target,) = job["targets"]
    assert target["status"] == "succeeded"
    assert target["message"] == (
        "created volume app01 (500 GiB) on svm_nfs, aggr1_n1, "
        "NFS export /app01 for 10.20.0.0/24, 10.20.1.15/32"
    )
    assert "Pre-checks passed. aggr1_n1: 12.0 TiB free" in target["log"]
    assert (
        '"POST /api/storage/volumes"' in target["log"]
        or "POST /api/storage/volumes" in target["log"]
    )
    assert "Discovery after the change: success" in target["log"]
    assert _changes(ontap_sim) == [
        "POST /api/protocols/nfs/export-policies",
        "POST /api/storage/volumes",
    ]
    policy = next(p for p in ontap_sim.state.policies.values() if p["name"] == "app01_export")
    assert [r["clients"][0]["match"] for r in policy["rules"]] == ["10.20.0.0/24", "10.20.1.15/32"]

    r = await client.get(f"/api/v1/storage/volumes?device_id={device_id}", headers=users["op"])
    app01 = next(v for v in r.json() if v["name"] == "app01")
    assert app01["size_bytes"] == 500 * GIB
    assert app01["nas_path"] == "/app01"
    assert app01["export_policy"] == "app01_export"
    assert app01["pool"] == "aggr1_n1"


async def test_iscsi_create_resize_delete(client, users, ontap_sim, queued_jobs, monkeypatch):
    monkeypatch.setattr(service.get_settings(), "job_require_approval", False)
    device_id = await _array(client, users["admin"], ontap_sim)
    job = await _job(client, users["stor"], device_id, **ISCSI)
    assert job["status"] == "queued"
    assert await _run(job["id"]) == "succeeded"
    lun = next(x for x in ontap_sim.state.luns.values() if x["name"] == "/vol/db01/lun0")
    assert lun["space"]["size"] == 150 * GIB
    assert lun["os_type"] == "linux"
    group = next(g for g in ontap_sim.state.igroups.values() if g["name"] == "db01_ig")
    assert [i["name"] for i in group["initiators"]] == ["iqn.1994-05.com.redhat:db01"]
    s = (await client.get(f"/api/v1/storage/systems/{device_id}", headers=users["op"])).json()
    assert {x["name"]: x["igroups"] for x in s["luns"]}["/vol/db01/lun0"] == ["db01_ig"]

    ontap_sim.state.requests.clear()
    body = {"operation": "resize-volume", "svm": "svm_san", "name": "db01", "size_gib": 400}
    job = await _job(client, users["stor"], device_id, **body)
    assert job["name"] == "Resize volume db01 to 400 GiB in svm_san on ontap-lab"
    assert await _run(job["id"]) == "succeeded"
    (target,) = (await _get(client, users["op"], job["id"]))["targets"]
    assert target["message"] == "resized volume db01 from 200 GiB to 400 GiB"
    assert len(_changes(ontap_sim)) == 1 and _changes(ontap_sim)[0].startswith("PATCH")

    ontap_sim.state.requests.clear()
    body = {"operation": "delete-volume", "svm": "svm_san", "name": "db01"}
    job = await _job(client, users["stor"], device_id, **body)
    assert await _run(job["id"]) == "succeeded"
    (target,) = (await _get(client, users["op"], job["id"]))["targets"]
    assert target["message"] == "deleted volume db01 and its 1 LUN(s)"
    changes = _changes(ontap_sim)
    assert changes[0].startswith("DELETE /api/protocols/san/lun-maps/")
    assert changes[-2].startswith("DELETE /api/storage/volumes/")
    assert changes[-1].startswith("DELETE /api/protocols/san/igroups/")
    assert not any(g["name"] == "db01_ig" for g in ontap_sim.state.igroups.values())
    r = await client.get(f"/api/v1/storage/volumes?device_id={device_id}", headers=users["op"])
    assert "db01" not in [v["name"] for v in r.json()]


async def test_dry_runs(client, users, ontap_sim, queued_jobs):
    device_id = await _array(client, users["admin"], ontap_sim)
    job = await _job(client, users["op"], device_id, **NFS, dry_run=True)
    assert job["status"] == "queued"  # dry runs need no approval
    assert job["name"].startswith("Pre-check: Create volume app01")
    assert await _run(job["id"]) == "succeeded"
    (target,) = (await _get(client, users["op"], job["id"]))["targets"]
    assert target["message"].startswith("pre-checks passed: would create volume app01")
    assert "Discovery after" not in target["log"]

    # aggr1_n2 is 82% full: 2 TiB more would take it past the 90% limit.
    job = await _job(
        client,
        users["op"],
        device_id,
        **{**NFS, "pool": "aggr1_n2", "size_gib": 2048},
        dry_run=True,
    )
    assert await _run(job["id"]) == "failed"
    (target,) = (await _get(client, users["op"], job["id"]))["targets"]
    assert target["message"] == "aggregate aggr1_n2 would be 92% full (limit 90%)"
    assert target["step"] == "pre-checks"
    assert _changes(ontap_sim) == []


async def test_array_changed_since_discovery(client, users, ontap_sim, queued_jobs, monkeypatch):
    monkeypatch.setattr(service.get_settings(), "job_require_approval", False)
    device_id = await _array(client, users["admin"], ontap_sim)
    job = await _job(client, users["op"], device_id, **NFS)
    ontap_sim.state.add_volume("app01", "svm_nfs", "aggr1_n1", GIB)  # made by someone else
    assert await _run(job["id"]) == "failed"
    (target,) = (await _get(client, users["op"], job["id"]))["targets"]
    assert target["message"] == "volume app01 already exists on SVM svm_nfs"
    assert "Discovery after" not in target["log"]


async def test_array_job_failure_refreshes_inventory(
    client, users, ontap_sim, queued_jobs, monkeypatch
):
    monkeypatch.setattr(service.get_settings(), "job_require_approval", False)
    device_id = await _array(client, users["admin"], ontap_sim)
    ontap_sim.state.fail_next_job = "Insufficient space in aggregate"
    job = await _job(client, users["op"], device_id, **{**NFS, "protocol": "none"})
    assert await _run(job["id"]) == "failed"
    (target,) = (await _get(client, users["op"], job["id"]))["targets"]
    assert "Insufficient space in aggregate" in target["message"]
    assert target["step"] == "create volume"
    assert "Discovery after the change: success" in target["log"]


async def test_cancel_before_the_change(client, users, ontap_sim, queued_jobs, monkeypatch):
    monkeypatch.setattr(service.get_settings(), "job_require_approval", False)
    device_id = await _array(client, users["admin"], ontap_sim)
    job = await _job(client, users["op"], device_id, **NFS)
    original = ontap.OntapDriver._pool_room

    async def room_then_cancel(self, *args):
        async with SessionLocal() as db:
            await db.execute(update(Job).where(Job.id == job["id"]).values(cancel_requested=True))
            await db.commit()
        return await original(self, *args)

    monkeypatch.setattr(ontap.OntapDriver, "_pool_room", room_then_cancel)
    assert await _run(job["id"]) == "cancelled"
    (target,) = (await _get(client, users["op"], job["id"]))["targets"]
    assert target["status"] == "cancelled"
    assert target["message"] == "cancelled before the change"
    assert _changes(ontap_sim) == []
