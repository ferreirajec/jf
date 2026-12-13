import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.jobs import service
from app.jobs.upgrade import Cancelled, compatible, same_version
from app.models import FirmwareChange, Job, JobTarget
from tests import sshsim
from tests.conftest import login
from tests.test_discovery import _credential, _device
from tests.test_ssh import SSH_PASSWORD_CRED

PLATFORMS = {
    # platform: (hostname, vendor, image file, version after)
    "cisco_ios": ("lab-sw-02", "Cisco", "cat9k_iosxe.17.12.04.SPA.bin", "17.12.4"),
    "cisco_nxos": ("lab-nx-01", "Cisco", "nxos64-cs.10.3.5.M.bin", "10.3(5)"),
    "arista_eos": ("lab-leaf-02", "Arista", "EOS-4.32.2F.swi", "4.32.2F"),
}
VERSION_BEFORE = {"cisco_ios": "17.9.4a", "cisco_nxos": "9.3(12)", "arista_eos": "4.31.2F"}


@pytest.fixture
def queued_jobs(monkeypatch):
    from app.jobs import queue

    jobs: list[int] = []
    monkeypatch.setattr(queue, "enqueue_job", jobs.append)
    return jobs


@pytest.fixture
def sim(ssh_sim, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "upgrade_reload_wait_seconds", 0)
    monkeypatch.setattr(settings, "upgrade_poll_interval_seconds", 0.2)
    monkeypatch.setattr(settings, "upgrade_reload_timeout_seconds", 20)
    yield ssh_sim
    for device in ssh_sim["devices"].values():
        device.reset()


@pytest.fixture
async def users(client, admin_headers):
    headers = {"admin": admin_headers}
    for key, name, role in [
        ("eng", "eng", "network-engineer"),
        ("op", "oper", "operator"),
        ("view", "view", "viewer"),
    ]:
        r = await client.post(
            "/api/v1/auth/users",
            headers=admin_headers,
            json={"username": name, "password": f"{name}-password-123", "role": role},
        )
        assert r.status_code == 201, r.text
        headers[key] = await login(client, name, f"{name}-password-123")
    return headers


def _image_body(platform: str, **extra) -> dict:
    _, vendor, filename, version = PLATFORMS[platform]
    return {
        "vendor": vendor,
        "platform": platform,
        "version": version,
        "filename": filename,
        "source_url": f"http://files.example.net/images/{filename}",
        "size_bytes": sshsim.IMAGES[filename].size,
        "md5": sshsim.IMAGES[filename].md5(filename),
        **extra,
    }


async def _image(client, headers, platform: str, **extra) -> int:
    r = await client.post(
        "/api/v1/firmware/images", headers=headers, json=_image_body(platform, **extra)
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _lab(client, headers, sim, platforms=tuple(PLATFORMS)) -> dict[str, int]:
    """SSH devices pointing at the simulator: {platform: device id}."""
    cid = await _credential(client, headers, SSH_PASSWORD_CRED)
    ids = {}
    for platform in platforms:
        hostname, vendor, _, _ = PLATFORMS[platform]
        device = await _device(
            client,
            headers,
            hostname=hostname,
            vendor=vendor,
            ssh_credential_id=cid,
            ssh_port=sim["ports"][platform],
            ssh_platform=platform,
        )
        ids[platform] = device["id"]
    return ids


async def _job(client, headers, image_id, device_ids, expect=201, **extra):
    r = await client.post(
        "/api/v1/jobs/firmware-upgrade",
        headers=headers,
        json={"image_id": image_id, "device_ids": device_ids, **extra},
    )
    assert r.status_code == expect, r.text
    return r.json()


async def _run(job_id: int) -> str | None:
    return await service.run_job(SessionLocal, job_id)


async def _get(client, headers, job_id):
    r = await client.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# --- helpers (no network) -------------------------------------------------------------------


def test_version_and_platform_helpers():
    assert same_version("17.12.4", " 17.12.4 ")
    assert same_version("4.32.2F", "4.32.2f")
    assert not same_version(None, "1")
    assert compatible("cisco_xe", "cisco_ios")
    assert compatible(None, "arista_eos")  # autodetected at run time
    assert not compatible("cisco_nxos", "cisco_ios")


# --- images -----------------------------------------------------------------------------------


async def test_images_crud_and_validation(client, users):
    body = _image_body("cisco_ios")
    r = await client.post("/api/v1/firmware/images", headers=users["op"], json=body)
    assert r.status_code == 403
    for bad in (
        {"platform": "junos"},
        {"filename": "../etc/passwd"},
        {"source_url": "file:///tmp/x.bin"},
        {"md5": "123"},
    ):
        r = await client.post("/api/v1/firmware/images", headers=users["eng"], json={**body, **bad})
        assert r.status_code == 422, bad
    image_id = await _image(client, users["eng"], "cisco_ios", md5=body["md5"].upper())
    images = (await client.get("/api/v1/firmware/images", headers=users["view"])).json()
    assert images[0]["md5"] == body["md5"]  # stored in lower case
    r = await client.patch(
        f"/api/v1/firmware/images/{image_id}", headers=users["eng"], json={"notes": "  LTS  "}
    )
    assert r.json()["notes"] == "LTS"
    r = await client.patch(
        f"/api/v1/firmware/images/{image_id}", headers=users["eng"], json={"version": None}
    )
    assert r.status_code == 422
    r = await client.delete(f"/api/v1/firmware/images/{image_id}", headers=users["eng"])
    assert r.status_code == 204


async def test_image_devices_eligibility(client, users, sim):
    headers = users["admin"]
    ids = await _lab(client, headers, sim)
    await _device(client, headers, hostname="no-ssh", management_ip="10.0.0.9", vendor="cisco")
    await client.patch(
        f"/api/v1/devices/{ids['cisco_ios']}", headers=headers, json={"model": "C9300-48P"}
    )
    image_id = await _image(client, headers, "cisco_ios", model_pattern="C9300-*")
    rows = {
        r["hostname"]: r
        for r in (
            await client.get(f"/api/v1/firmware/images/{image_id}/devices", headers=headers)
        ).json()
    }
    assert set(rows) == {"lab-sw-02", "lab-nx-01", "no-ssh"}  # Cisco only
    assert rows["lab-sw-02"]["eligible"] and rows["lab-sw-02"]["reason"] is None
    assert rows["lab-nx-01"]["reason"] == "platform is cisco_nxos, the image is for cisco_ios"
    assert rows["no-ssh"]["reason"] == "no SSH credential"

    await client.patch(
        f"/api/v1/devices/{ids['cisco_ios']}", headers=headers, json={"model": "C9500-24Y4C"}
    )
    rows = (await client.get(f"/api/v1/firmware/images/{image_id}/devices", headers=headers)).json()
    sw = next(r for r in rows if r["hostname"] == "lab-sw-02")
    assert sw["reason"] == "model C9500-24Y4C does not match C9300-*"


# --- approvals --------------------------------------------------------------------------------


async def test_create_validation(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim)
    image_id = await _image(client, users["admin"], "cisco_ios")
    await _job(client, users["view"], image_id, [ids["cisco_ios"]], expect=403)
    r = await _job(client, users["op"], image_id, [ids["cisco_nxos"]], expect=422)
    assert "lab-nx-01: platform is cisco_nxos" in r["detail"]
    await _job(client, users["op"], image_id, [999], expect=404)
    now = datetime.now(UTC)
    await _job(
        client,
        users["op"],
        image_id,
        [ids["cisco_ios"]],
        expect=422,
        scheduled_at=(now + timedelta(hours=2)).isoformat(),
        window_end=(now + timedelta(hours=1)).isoformat(),
    )
    job = await _job(client, users["op"], image_id, [ids["cisco_ios"]])
    r = await _job(client, users["op"], image_id, [ids["cisco_ios"]], expect=409)
    assert f"lab-sw-02 (job {job['id']})" in r["detail"]
    assert queued_jobs == []


async def test_four_eyes_approval(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim)
    image_id = await _image(client, users["admin"], "cisco_ios")
    job = await _job(client, users["eng"], image_id, [ids["cisco_ios"]], comment="CVE fix")
    assert job["status"] == "pending-approval"
    assert job["name"] == "Upgrade to Cisco 17.12.4"
    assert job["created_by"] == "eng"
    assert job["params"]["filename"] == "cat9k_iosxe.17.12.04.SPA.bin"
    assert job["actions"] == ["reject", "cancel"]  # not approve: own job
    assert job["targets"][0]["status"] == "pending"

    r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
    assert r.status_code == 403
    r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["op"])
    assert r.status_code == 403  # operators cannot approve
    summary = (await client.get("/api/v1/jobs/summary", headers=users["admin"])).json()
    assert summary["awaiting_my_approval"] == 1 and summary["active"] == 1
    summary = (await client.get("/api/v1/jobs/summary", headers=users["eng"])).json()
    assert summary["awaiting_my_approval"] == 0

    r = await client.post(
        f"/api/v1/jobs/{job['id']}/approve", headers=users["admin"], json={"comment": "ok"}
    )
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["status"] == "queued" and approved["approved_by"] == "admin"
    assert queued_jobs == [job["id"]]
    assert [(e["action"], e["username"], e["detail"]) for e in approved["events"]] == [
        ("created", "eng", "CVE fix"),
        ("approved", "admin", "ok"),
    ]
    r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["admin"])
    assert r.status_code == 409


async def test_self_approval_setting_and_no_approval(client, users, sim, queued_jobs, monkeypatch):
    ids = await _lab(client, users["admin"], sim, ["cisco_ios"])
    image_id = await _image(client, users["admin"], "cisco_ios")
    settings = get_settings()
    monkeypatch.setattr(settings, "job_allow_self_approval", True)
    job = await _job(client, users["eng"], image_id, [ids["cisco_ios"]])
    assert "approve" in job["actions"]
    r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
    assert r.json()["status"] == "queued"
    await client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=users["eng"])

    monkeypatch.setattr(settings, "job_require_approval", False)
    job = await _job(client, users["op"], image_id, [ids["cisco_ios"]])
    assert job["status"] == "queued"
    assert [e["action"] for e in job["events"]] == ["created", "auto-approved"]
    assert queued_jobs == [job["id"] - 1, job["id"]]


async def test_reject_and_cancel(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim)
    image_id = await _image(client, users["admin"], "cisco_ios")
    job = await _job(client, users["op"], image_id, [ids["cisco_ios"]])
    r = await client.post(f"/api/v1/jobs/{job['id']}/reject", headers=users["eng"], json={})
    assert r.status_code == 422  # a reason is required
    r = await client.post(
        f"/api/v1/jobs/{job['id']}/reject", headers=users["eng"], json={"comment": "not now"}
    )
    rejected = r.json()
    assert rejected["status"] == "rejected" and rejected["actions"] == []
    assert rejected["targets"][0]["status"] == "cancelled"
    assert rejected["events"][-1]["detail"] == "not now"

    job = await _job(client, users["op"], image_id, [ids["cisco_ios"]])  # device free again
    r = await client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=users["view"])
    assert r.status_code == 403
    r = await client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=users["op"])
    assert r.json()["status"] == "cancelled"
    r = await client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=users["op"])
    assert r.status_code == 409

    jobs = (await client.get("/api/v1/jobs", headers=users["view"])).json()
    assert jobs["total"] == 2
    assert [j["status"] for j in jobs["items"]] == ["cancelled", "rejected"]
    assert jobs["items"][0]["target_status"] == {"cancelled": 1}
    r = await client.get("/api/v1/jobs", headers=users["view"], params={"active": "true"})
    assert r.json()["total"] == 0
    r = await client.get(
        "/api/v1/jobs", headers=users["view"], params={"device_id": ids["cisco_nxos"]}
    )
    assert r.json()["total"] == 0


async def test_schedule_window_and_recovery(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim)
    ios = await _image(client, users["admin"], "cisco_ios")
    eos = await _image(client, users["admin"], "arista_eos")
    nxos = await _image(client, users["admin"], "cisco_nxos")
    now = datetime.now(UTC)
    later = await _job(
        client,
        users["op"],
        ios,
        [ids["cisco_ios"]],
        scheduled_at=(now + timedelta(hours=2)).isoformat(),
        window_end=(now + timedelta(hours=4)).isoformat(),
    )
    missed = await _job(
        client,
        users["op"],
        eos,
        [ids["arista_eos"]],
        scheduled_at=(now + timedelta(hours=1)).isoformat(),
        window_end=(now + timedelta(hours=1, minutes=30)).isoformat(),
    )
    for job in (later, missed):
        r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
        assert r.json()["status"] == "scheduled"
    assert queued_jobs == []

    async with SessionLocal() as db:
        assert await service.dispatch_due(db, now + timedelta(minutes=30)) == []
        assert await service.dispatch_due(db, now + timedelta(hours=3)) == [later["id"]]
    assert (await _get(client, users["op"], later["id"]))["status"] == "queued"
    expired = await _get(client, users["op"], missed["id"])
    assert expired["status"] == "failed"
    assert expired["targets"][0]["status"] == "skipped"
    assert expired["targets"][0]["message"] == "maintenance window missed"
    assert expired["events"][-1]["action"] == "expired"

    # A job the worker never picked up is sent again; one whose worker died is failed.
    dead = await _job(client, users["op"], nxos, [ids["cisco_nxos"]])
    await client.post(f"/api/v1/jobs/{dead['id']}/approve", headers=users["eng"])
    async with SessionLocal() as db:
        await db.execute(
            update(Job)
            .where(Job.id == dead["id"])
            .values(status="running", heartbeat_at=now - timedelta(minutes=30))
        )
        await db.execute(
            update(JobTarget).where(JobTarget.job_id == dead["id"]).values(status="running")
        )
        await db.execute(
            update(Job).where(Job.id == later["id"]).values(queued_at=now - timedelta(minutes=30))
        )
        await db.commit()
        queued_jobs.clear()
        assert await service.dispatch_due(db, now) == [later["id"]]
    assert queued_jobs == [later["id"]]
    died = await _get(client, users["op"], dead["id"])
    assert died["status"] == "failed"
    assert died["targets"][0]["message"].startswith("interrupted")


async def test_scheduler_skips_devices_in_a_running_job(client, users, sim, monkeypatch):
    from app.workers import tasks

    sent: list[int] = []
    monkeypatch.setattr(tasks.discover_device, "delay", sent.append)
    ids = await _lab(client, users["admin"], sim, ["cisco_ios", "arista_eos"])
    image_id = await _image(client, users["admin"], "cisco_ios")
    job = await _job(client, users["op"], image_id, [ids["cisco_ios"]])
    async with SessionLocal() as db:
        await db.execute(
            update(JobTarget).where(JobTarget.job_id == job["id"]).values(status="running")
        )
        await db.commit()
        assert await tasks._queue_stale(db) == 1  # only the Arista


# --- running against the simulator ----------------------------------------------------------


async def test_dry_run_needs_no_approval_and_changes_nothing(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim, ["cisco_ios"])
    image_id = await _image(client, users["admin"], "cisco_ios")
    job = await _job(client, users["op"], image_id, [ids["cisco_ios"]], dry_run=True)
    assert job["status"] == "queued" and job["name"] == "Pre-check to Cisco 17.12.4"
    assert queued_jobs == [job["id"]]
    assert await _run(job["id"]) == "succeeded"
    assert await _run(job["id"]) is None  # never runs twice

    done = await _get(client, users["op"], job["id"])
    target = done["targets"][0]
    assert target["status"] == "succeeded"
    assert target["version_before"] == "17.9.4a" and target["version_after"] is None
    assert target["message"] == (
        "pre-checks passed: running 17.9.4a; cat9k_iosxe.17.12.04.SPA.bin would be copied "
        "from http://files.example.net/images/cat9k_iosxe.17.12.04.SPA.bin; then reload"
    )
    assert "$ dir flash:" in target["log"]
    assert [e["action"] for e in done["events"]] == [
        "created",
        "auto-approved",
        "started",
        "finished",
    ]
    device = sim["devices"]["cisco_ios"]
    assert device.reloads == 0 and "cat9k_iosxe.17.12.04.SPA.bin" not in device.files
    d = (await client.get(f"/api/v1/devices/{ids['cisco_ios']}", headers=users["op"])).json()
    assert d["status"] == "unknown"  # untouched by a dry run


async def test_upgrade_all_platforms(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim)
    for platform, device_id in ids.items():
        image_id = await _image(client, users["admin"], platform)
        job = await _job(client, users["op"], image_id, [device_id], name=f"upgrade {platform}")
        await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
    await asyncio.gather(*(_run(job_id) for job_id in queued_jobs))

    for job_id, (platform, device_id) in zip(queued_jobs, ids.items(), strict=True):
        done = await _get(client, users["op"], job_id)
        target = done["targets"][0]
        assert done["status"] == "succeeded", target
        version = PLATFORMS[platform][3]
        assert target["message"] == f"upgraded {VERSION_BEFORE[platform]} → {version}"
        assert target["version_after"] == version
        assert "copy http://files.example.net/images/" in target["log"]
        assert "Discovery after the upgrade: success" in target["log"]
        assert sim["devices"][platform].reloads == 1

        d = (await client.get(f"/api/v1/devices/{device_id}", headers=users["op"])).json()
        assert d["firmware_version"] == version and d["status"] == "online"
        async with SessionLocal() as db:
            change = await db.scalar(
                select(FirmwareChange).where(FirmwareChange.device_id == device_id)
            )
            assert change.new_version == version
        history = (
            await client.get(f"/api/v1/devices/{device_id}/jobs", headers=users["op"])
        ).json()
        assert history[0]["job_id"] == job_id and history[0]["status"] == "succeeded"

    # Already there: nothing to do.
    image = next(
        i
        for i in (await client.get("/api/v1/firmware/images", headers=users["op"])).json()
        if i["platform"] == "arista_eos"
    )
    job = await _job(client, users["op"], image["id"], [ids["arista_eos"]], dry_run=True)
    assert await _run(job["id"]) == "succeeded"
    target = (await _get(client, users["op"], job["id"]))["targets"][0]
    assert target["status"] == "skipped" and target["message"] == "already running 4.32.2F"


async def test_stage_without_reload(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim, ["arista_eos"])
    image_id = await _image(client, users["admin"], "arista_eos")
    job = await _job(client, users["op"], image_id, [ids["arista_eos"]], reload=False)
    await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
    assert await _run(job["id"]) == "succeeded"
    target = (await _get(client, users["op"], job["id"]))["targets"][0]
    assert target["message"].startswith("EOS-4.32.2F.swi staged and set to boot")
    device = sim["devices"]["arista_eos"]
    assert device.saved_boot == "flash:EOS-4.32.2F.swi" and device.reloads == 0


async def test_failures_stop_the_job(client, users, sim, queued_jobs):
    ids = await _lab(client, users["admin"], sim, ["cisco_ios"])
    cid = (await client.get("/api/v1/credentials", headers=users["admin"])).json()[0]["id"]
    second = await _device(
        client,
        users["admin"],
        hostname="lab-sw-03",
        vendor="Cisco",
        ssh_credential_id=cid,
        ssh_port=sim["ports"]["cisco_ios"],
        ssh_platform="cisco_ios",
    )
    image_id = await _image(client, users["admin"], "cisco_ios", md5="0" * 32)
    job = await _job(
        client, users["op"], image_id, [ids["cisco_ios"], second["id"]], max_failures=1
    )
    await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
    assert await _run(job["id"]) == "failed"
    first, other = (await _get(client, users["op"], job["id"]))["targets"]
    assert first["status"] == "failed" and first["step"] == "verify"
    assert first["message"].startswith("verify: the MD5 of the copied file is ")
    assert other["status"] == "skipped"
    assert other["message"] == "not started: the job stopped after 1 failure(s)"
    d = (await client.get(f"/api/v1/devices/{ids['cisco_ios']}", headers=users["op"])).json()
    assert d["status"] == "unknown"  # back from maintenance
    assert sim["devices"]["cisco_ios"].reloads == 0


@pytest.mark.parametrize(
    ("change", "step", "message"),
    [
        (
            {"size_bytes": 5_000_000_000},
            "pre-checks",
            "not enough space on flash: 1,125 MB free, the image needs 5,000 MB",
        ),
        (
            {"source_url": "http://files.example.net/missing.bin"},
            "copy",
            "copy: %Error opening http://files.example.net/missing.bin (No such file or directory)",
        ),
        (
            {"source_url": None},
            "pre-checks",
            "flash:cat9k_iosxe.17.12.04.SPA.bin is not on the device and the image has no URL",
        ),
    ],
)
async def test_failed_checks(client, users, sim, queued_jobs, change, step, message):
    ids = await _lab(client, users["admin"], sim, ["cisco_ios"])
    image_id = await _image(client, users["admin"], "cisco_ios", **change)
    job = await _job(client, users["op"], image_id, [ids["cisco_ios"]])
    await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
    assert await _run(job["id"]) == "failed"
    target = (await _get(client, users["op"], job["id"]))["targets"][0]
    assert (target["step"], target["message"]) == (step, message)


async def test_cancel_while_running(client, users, sim, queued_jobs, monkeypatch):
    ids = await _lab(client, users["admin"], sim, ["cisco_ios"])
    cid = (await client.get("/api/v1/credentials", headers=users["admin"])).json()[0]["id"]
    second = await _device(
        client,
        users["admin"],
        hostname="lab-sw-03",
        vendor="Cisco",
        ssh_credential_id=cid,
        ssh_port=sim["ports"]["cisco_ios"],
        ssh_platform="cisco_ios",
    )

    def slow_upgrade(host, port, auth, platform, image, options, progress, **_):
        progress.on_step("copy")
        if progress.cancel.wait(timeout=10):
            raise Cancelled("cancelled")
        raise AssertionError("the cancellation never arrived")

    monkeypatch.setattr(service, "run_upgrade", slow_upgrade)
    image_id = await _image(client, users["admin"], "cisco_ios")
    job = await _job(client, users["op"], image_id, [ids["cisco_ios"], second["id"]])
    await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["eng"])
    task = asyncio.create_task(_run(job["id"]))
    for _ in range(100):
        running = await _get(client, users["op"], job["id"])
        if running["targets"][0]["step"] == "copy":
            break
        await asyncio.sleep(0.1)
    assert running["status"] == "running" and running["actions"] == ["cancel"]
    r = await client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=users["op"])
    assert r.json()["cancel_requested"] and r.json()["actions"] == []
    assert await asyncio.wait_for(task, 15) == "cancelled"
    done = await _get(client, users["op"], job["id"])
    assert [(t["status"], t["message"]) for t in done["targets"]] == [
        ("cancelled", "cancelled before the copy step"),
        ("cancelled", "job cancelled"),
    ]
    assert [e["action"] for e in done["events"]][-2:] == ["cancel-requested", "finished"]
