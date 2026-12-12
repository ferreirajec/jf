"""ONTAP software update through the REST API, as a firmware-upgrade job."""

# ruff: noqa: F811  (the fixtures imported from test_storage are parameters below)

import pytest
from sqlalchemy import update

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import Job
from app.storage import upgrade as ontap_upgrade
from tests.test_discovery import _device
from tests.test_storage import NFS, _array, _get, _job, _run, queued_jobs, users  # noqa: F401

URL = "http://files.example.net/ontap/9151_q_image.tgz"


@pytest.fixture
def sim(ontap_sim, monkeypatch):
    monkeypatch.setattr(get_settings(), "upgrade_poll_interval_seconds", 0.1)
    ontap_sim.state.seconds_per_node = 0.3
    return ontap_sim


async def _image(client, headers, version="9.15.1", url=URL, **extra) -> int:
    body = {
        "vendor": "NetApp",
        "platform": "netapp_ontap",
        "version": version,
        "filename": url.rsplit("/", 1)[-1] if url else "9151_q_image.tgz",
        "source_url": url,
        **extra,
    }
    r = await client.post("/api/v1/firmware/images", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _upgrade(client, headers, image_id, device_id, expect=201, **extra):
    r = await client.post(
        "/api/v1/jobs/firmware-upgrade",
        headers=headers,
        json={"image_id": image_id, "device_ids": [device_id], **extra},
    )
    assert r.status_code == expect, r.text
    return r.json()


def _changes(sim) -> list[str]:
    return [r for r in sim.state.requests if not r.startswith("GET")]


async def _target(client, headers, job_id):
    (target,) = (await _get(client, headers, job_id))["targets"]
    return target


async def test_eligibility(client, users, sim):
    h = users["admin"]
    array = await _array(client, h, sim)
    no_api = await _device(client, h, hostname="old-array", vendor="NetApp", device_type="storage")
    image = await _image(client, h)
    r = await client.get(f"/api/v1/firmware/images/{image}/devices", headers=h)
    rows = {d["hostname"]: d for d in r.json()}
    assert rows["ontap-lab"]["eligible"] is True
    assert rows["ontap-lab"]["ssh_platform"] == "netapp_ontap"
    assert rows["ontap-lab"]["firmware_version"] == "9.14.1P3"
    assert rows["old-array"]["reason"] == "no API credential"
    await _upgrade(client, h, image, no_api["id"], 422)

    cisco = await client.post(
        "/api/v1/firmware/images",
        headers=h,
        json={
            "vendor": "Cisco",
            "platform": "cisco_ios",
            "version": "17.12.4",
            "filename": "x.bin",
        },
    )
    r = await _upgrade(client, h, cisco.json()["id"], array, 422)
    assert "ontap-lab: no SSH credential" in r["detail"]


async def test_dry_run_reads_only(client, users, sim, queued_jobs):
    array = await _array(client, users["admin"], sim)
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, array, dry_run=True)
    assert job["status"] == "queued"
    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["message"] == (
        f"pre-checks passed: 9.14.1P3 → 9.15.1, 2 node(s); package would be downloaded from {URL}; "
        "health checks: no errors or warnings"
    )
    assert "Storage health checks before the update: no errors or warnings" in t["log"]
    assert "[ok] SAN paths: 1 initiator with paths through both nodes" in t["log"]
    assert t["version_before"] == "9.14.1P3"
    assert _changes(sim) == []


async def test_update_with_approval(client, users, sim, queued_jobs):
    array = await _array(client, users["admin"], sim)
    image = await _image(client, users["admin"], md5="0" * 32)
    job = await _upgrade(client, users["op"], image, array, comment="CHG-3001")
    assert job["status"] == "pending-approval"
    r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["stor"], json={})
    assert r.status_code == 200, r.text

    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["status"] == "succeeded"
    assert t["message"] == "updated from 9.14.1P3 to 9.15.1"
    assert (t["version_before"], t["version_after"]) == ("9.14.1P3", "9.15.1")
    log = t["log"]
    assert "MD5 not used" in log
    assert "POST /api/cluster/software/download" in log
    assert "[warning] Manual checks" in log
    assert "update completed" in log
    assert "Discovery after the update: success" in log
    assert "Storage health checks after the update: no errors or warnings" in log
    assert _changes(sim) == [
        "POST /api/cluster/software/download",
        "PATCH /api/cluster/software",  # validate_only
        "PATCH /api/cluster/software",  # the update
    ]
    assert all(n["version"]["full"].startswith("NetApp Release 9.15.1:") for n in sim.state.nodes)

    d = (await client.get(f"/api/v1/devices/{array}", headers=users["op"])).json()
    assert d["firmware_version"] == "9.15.1"
    assert d["status"] == "online"
    fw = (await client.get(f"/api/v1/devices/{array}/firmware", headers=users["op"])).json()
    assert fw["history"][0]["previous_version"] == "9.14.1P3"
    assert fw["history"][0]["new_version"] == "9.15.1"

    # Running it again: nothing to do.
    again = await _upgrade(client, users["admin"], image, array, dry_run=True)
    assert await _run(again["id"]) == "succeeded"
    assert (await _target(client, users["op"], again["id"]))["status"] == "skipped"


async def test_stage_only(client, users, sim, queued_jobs, monkeypatch):
    monkeypatch.setattr(get_settings(), "job_require_approval", False)
    array = await _array(client, users["admin"], sim)
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, array, reload=False)
    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["message"] == (
        "package 9.15.1 on the cluster and update checks passed (1 warning(s): Manual checks); "
        "the update was not started"
    )
    assert sim.state.update is None
    assert [p["version"] for p in sim.state.packages] == ["9.14.1P3", "9.15.1"]

    # The package is there now: the dry run also runs ONTAP's checks.
    job = await _upgrade(client, users["op"], image, array, dry_run=True)
    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["message"].endswith(
        "package already on the cluster; health checks: no errors or warnings; "
        "update checks passed (1 warning(s): Manual checks)"
    )


@pytest.mark.parametrize(
    ("version", "url", "setup", "step", "message"),
    [
        ("9.15.1", "http://files.example.net/nope.tgz", None, "copy", "HTTP 404"),
        (
            "9.13.1P8",
            "http://f.example.net/9131P8_q_image.tgz",
            None,
            "verify",
            "Cannot update from 9.14.1P3 to 9.13.1P8",
        ),
        (
            "9.15.1",
            URL,
            "validation",
            "verify",
            "update checks failed: Aggregate status: aggr1_n2 is offline",
        ),
    ],
)
async def test_failed_checks(
    client, users, sim, queued_jobs, monkeypatch, version, url, setup, step, message
):
    monkeypatch.setattr(get_settings(), "job_require_approval", False)
    array = await _array(client, users["admin"], sim)
    if setup == "validation":
        sim.state.validation_error = "aggr1_n2 is offline"
    image = await _image(client, users["admin"], version=version, url=url)
    job = await _upgrade(client, users["op"], image, array)
    assert await _run(job["id"]) == "failed"
    t = await _target(client, users["op"], job["id"])
    assert t["step"] == step
    assert message in t["message"]
    assert sim.state.update is None
    assert "Discovery after" not in t["log"]


async def test_update_paused_on_error(client, users, sim, queued_jobs, monkeypatch):
    monkeypatch.setattr(get_settings(), "job_require_approval", False)
    array = await _array(client, users["admin"], sim)
    sim.state.fail_update_on_node = 2
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, array)
    assert await _run(job["id"]) == "failed"
    t = await _target(client, users["op"], job["id"])
    assert t["step"] == "upgrade"
    assert t["message"].startswith("the update is paused_on_error: Node ontap-lab-02")
    assert "Discovery after the update: success" in t["log"]
    # Half way: the cluster still reports the old version.
    d = (await client.get(f"/api/v1/devices/{array}", headers=users["op"])).json()
    assert d["firmware_version"] == "9.14.1P3"
    assert d["status"] == "online"

    # A new job refuses to start while ONTAP has a paused update.
    again = await _upgrade(client, users["op"], image, array)
    assert await _run(again["id"]) == "failed"
    t = await _target(client, users["op"], again["id"])
    assert t["message"] == "an ONTAP update is already paused_on_error on the cluster"


async def test_cancel_pauses_the_update(client, users, sim, queued_jobs, monkeypatch):
    monkeypatch.setattr(get_settings(), "job_require_approval", False)
    sim.state.seconds_per_node = 30
    array = await _array(client, users["admin"], sim)
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, array)
    original = ontap_upgrade._software

    async def software_then_cancel(driver):
        result = await original(driver)
        if sim.state.update:
            async with SessionLocal() as db:
                await db.execute(
                    update(Job).where(Job.id == job["id"]).values(cancel_requested=True)
                )
                await db.commit()
        return result

    monkeypatch.setattr(ontap_upgrade, "_software", software_then_cancel)
    assert await _run(job["id"]) == "cancelled"
    t = await _target(client, users["op"], job["id"])
    assert t["message"] == (
        "cancelled: the update is paused on the array; resume or cancel it in ONTAP"
    )
    assert sim.state.update["state"] == "paused_by_user"
    assert "PATCH /api/cluster/software" in _changes(sim)[-1]


async def test_storage_and_upgrade_jobs_exclude_each_other(client, users, sim, queued_jobs):
    array = await _array(client, users["admin"], sim)
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, array)
    r = await _job(client, users["op"], array, 409, **NFS)
    assert f"active upgrade job {job['id']}" in r["detail"]
    await client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=users["op"], json={})

    await _job(client, users["op"], array, **NFS)
    r = await _upgrade(client, users["op"], image, array, 409)
    assert "Already in an active job: ontap-lab" in r["detail"]
