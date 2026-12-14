"""HPE arrays before and during an update: the readiness checks (NimbleOS and WSAPI) and the
NimbleOS software update as a firmware-upgrade job, against tests/hpesim.py."""

# ruff: noqa: F811 - the fixtures imported from test_storage are used as arguments
import pytest

from app.core.config import get_settings
from app.storage.hpe_upgrade import matches
from tests.hpesim import NIMBLE_BLOCKED, NIMBLE_NEXT
from tests.test_hpe_storage import _hpe
from tests.test_storage import _get, _run, queued_jobs, users  # noqa: F401 - fixtures


@pytest.fixture
def sim(nimble_sim, monkeypatch):
    monkeypatch.setattr(get_settings(), "upgrade_poll_interval_seconds", 0.05)
    return nimble_sim


@pytest.fixture
def no_approval(monkeypatch):
    monkeypatch.setattr(get_settings(), "job_require_approval", False)


async def _readiness(client, headers, device_id) -> dict:
    r = await client.post(f"/api/v1/storage/systems/{device_id}/readiness", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _lines(report: dict) -> list[str]:
    return [f"[{c['status']}] {c['area']}: {c['detail']}" for c in report["checks"]]


async def _image(client, headers, version="6.1.2.300", platform="hpe_nimble", expect=201):
    r = await client.post(
        "/api/v1/firmware/images",
        headers=headers,
        json={
            "vendor": "HPE",
            "platform": platform,
            "version": version,
            "filename": f"NOS-{version}.upg",
        },
    )
    assert r.status_code == expect, r.text
    return r.json()["id"] if expect == 201 else r.json()


async def _upgrade(client, headers, image_id, device_id, expect=201, **extra) -> dict:
    r = await client.post(
        "/api/v1/jobs/firmware-upgrade",
        headers=headers,
        json={"image_id": image_id, "device_ids": [device_id], **extra},
    )
    assert r.status_code == expect, r.text
    return r.json()


async def _target(client, headers, job_id) -> dict:
    (target,) = (await _get(client, headers, job_id))["targets"]
    return target


def test_version_match():
    assert matches("6.1.2.300-1045123-opt", "6.1.2.300")
    assert matches("6.1.2.300-1045123-opt", "6.1.2.300-1045123-opt")
    assert not matches("6.1.2.300-1045123-opt", "6.1.2.30")
    assert not matches(None, "6.1.2.300")


# --- readiness -----------------------------------------------------------------------------


async def test_nimble_readiness(client, users, sim):
    device_id = await _hpe(client, users["admin"], sim, "hpe_nimble", "nimble-grp01")
    report = await _readiness(client, users["op"], device_id)
    assert report["ready"] is True
    assert report["summary"] == "no errors, 2 warning(s)"
    lines = _lines(report)
    assert "[ok] Controllers: active / standby: nimble-a01 (A active, B standby)" in lines
    assert "[warning] Shelves: nimble-a01 shelf AF-208417-ES1: fans degraded" in lines
    assert "[ok] Network: FC ports online: nimble-a01 ctrl A ×2; nimble-a01 ctrl B ×2" in lines
    assert (
        "[ok] SAN paths: 1 FC initiator logged in through both controllers: "
        "10:00:00:90:fa:1b:2c:3d (hv-backup)"
    ) in lines
    # The acknowledged critical alarm is not counted; the open warning is.
    assert (
        "[warning] Alarms: 1 open warning alarm(s): nimble-a01: Fan 2 of shelf "
        "AF-208417-ES1 is degraded"
    ) in lines
    assert sim.state.writes == []

    # A controller power failure, an update left half-way and an FC host seen through one
    # controller only: not ready.
    sim.state.node_down = True
    sim.state.data["groups"][0]["update_state"] = "paused"
    sim.state.data["fibre_channel_sessions"].pop()
    report = await _readiness(client, users["op"], device_id)
    assert report["ready"] is False
    errors = [line for line in _lines(report) if line.startswith("[error]")]
    assert errors == [
        "[error] Group: a software update is paused: finish or resume it on the array first",
        "[error] Controllers: nimble-a01 ctrl B: power failed",
        "[error] SAN paths: 10:00:00:90:fa:1b:2c:3d (hv-backup): logged in only through "
        "nimble-a01 ctrl A, not through nimble-a01 ctrl B: the host loses its volumes when "
        "the controllers fail over",
    ]

    # A read-only role that cannot see the alarms: the rest is still checked.
    sim.state.reset()
    sim.state.deny = {"alarms"}
    report = await _readiness(client, users["op"], device_id)
    assert "[warning] Alarms: could not be checked" in "\n".join(_lines(report))


async def test_wsapi_readiness(client, users, wsapi_sim):
    device_id = await _hpe(client, users["admin"], wsapi_sim, "hpe_alletra", "alletra-mp01")
    report = await _readiness(client, users["op"], device_id)
    assert report["ready"] is True
    lines = _lines(report)
    assert lines[0].startswith("[info] System: the OS of this array is updated through the Service")
    assert "[ok] System: alletra-mp01: OS 10.4.2, 2 nodes online" in lines
    assert "[ok] Host ports: 6 host ports ready, each with its partner" in lines
    assert "[warning] CPGs: SSD_r1 is degraded" in lines
    assert (
        "[ok] SAN paths: 2 hosts logged in through two nodes: esx01 (nodes 0, 1), "
        "sql-host (nodes 0, 1)"
    ) in lines
    assert any(
        line.startswith("[warning] SAN paths: esx02: logged in only through node 0")
        for line in lines
    )
    assert wsapi_sim.state.writes == []

    wsapi_sim.state.node_down = True
    report = await _readiness(client, users["op"], device_id)
    assert report["ready"] is False
    errors = [line for line in _lines(report) if line.startswith("[error]")]
    assert errors[0] == (
        "[error] System: node(s) 1 not online; the update restarts the nodes one at a time "
        "and needs every node up"
    )
    assert "[error] Host ports: host port(s) not ready: 1:2:1, 1:2:2" in errors[1]
    assert "no ready partner port for 0:2:1 (partner 1:2:1), 0:2:2 (partner 1:2:2)" in errors[2]


async def test_wsapi_has_no_update_job(client, users, wsapi_sim):
    r = await _image(client, users["admin"], "10.4.3", "hpe_alletra", expect=422)
    assert "updated through the Service Processor / SSMC or DSCC" in str(r["detail"])


# --- NimbleOS update -----------------------------------------------------------------------


async def test_nimble_eligibility_and_dry_run(client, users, sim, queued_jobs):
    h = users["admin"]
    device_id = await _hpe(client, h, sim, "hpe_nimble", "nimble-grp01")
    image = await _image(client, h)
    r = await client.get(f"/api/v1/firmware/images/{image}/devices", headers=h)
    rows = {d["hostname"]: d for d in r.json()}
    assert rows["nimble-grp01"]["eligible"] is True
    assert rows["nimble-grp01"]["firmware_version"] == "6.1.2.200"

    job = await _upgrade(client, users["op"], image, device_id, dry_run=True)
    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["message"] == (
        f"pre-checks passed: 6.1.2.200 → {NIMBLE_NEXT}; package would be downloaded from "
        "HPE; health checks: no errors, 2 warning(s)"
    )
    assert (
        f"Versions offered to the group: 6.1.2.200-1035784-opt (installed), {NIMBLE_NEXT} "
        in t["log"]
    )
    assert t["version_before"] == "6.1.2.200"
    assert sim.state.writes == []


async def test_nimble_update(client, users, sim, queued_jobs):
    device_id = await _hpe(client, users["admin"], sim, "hpe_nimble", "nimble-grp01")
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, device_id, comment="CHG-4410")
    assert job["status"] == "pending-approval"
    r = await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["stor"], json={})
    assert r.status_code == 200, r.text

    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["message"] == "updated from 6.1.2.200 to 6.1.2.300"
    assert (t["version_before"], t["version_after"]) == ("6.1.2.200", "6.1.2.300")
    log = t["log"]
    assert "download downloading: 50%" in log
    assert "[info] All precheck tests passed" in log
    assert "array not answering" in log  # the failover, survived with a new session
    assert "Updating controller B" in log
    assert "Storage health checks after the update: no errors, 2 warning(s)" in log
    assert "Discovery after the update: success" in log
    group = sim.state.data["groups"][0]["id"]
    assert sim.state.writes == [
        f"POST /v1/groups/{group}/actions/software_download",
        f"POST /v1/groups/{group}/actions/software_update_precheck",
        f"POST /v1/groups/{group}/actions/software_update_start",
    ]
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=users["op"])).json()
    assert d["firmware_version"] == "6.1.2.300"
    assert d["status"] == "online"

    # Running it again: nothing to do.
    again = await _upgrade(client, users["admin"], image, device_id, dry_run=True)
    assert await _run(again["id"]) == "succeeded"
    assert (await _target(client, users["op"], again["id"]))["status"] == "skipped"


async def test_nimble_stage_only(client, users, sim, queued_jobs, no_approval):
    device_id = await _hpe(client, users["admin"], sim, "hpe_nimble", "nimble-grp01")
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, device_id, reload=False)
    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["message"] == (
        f"NimbleOS {NIMBLE_NEXT} downloaded and NimbleOS update checks passed; "
        "the update was not started"
    )
    assert sim.state.data["groups"][0]["version_current"].startswith("6.1.2.200")

    # Downloaded now: the dry run also runs NimbleOS's checks.
    job = await _upgrade(client, users["op"], image, device_id, dry_run=True)
    assert await _run(job["id"]) == "succeeded"
    t = await _target(client, users["op"], job["id"])
    assert t["message"].endswith(
        "package already downloaded; health checks: no errors, 2 warning(s); "
        "NimbleOS update checks passed"
    )


@pytest.mark.parametrize(
    ("version", "setup", "step", "message"),
    [
        ("6.3.0.0", None, "pre-checks", "NimbleOS 6.3.0.0 is not offered to this group"),
        (NIMBLE_BLOCKED, None, "pre-checks", "is blocked: the group has an unsupported"),
        ("6.1.2.300", "node_down", "pre-checks", "storage not ready for the update: Controllers"),
        ("6.1.2.300", "update_fails", "upgrade", "the update is failed (error SM_ctrlr_not_ready)"),
        ("6.1.2.300", "precheck", "verify", "NimbleOS update checks failed"),
    ],
)
async def test_nimble_failures(
    client, users, sim, queued_jobs, no_approval, version, setup, step, message
):
    device_id = await _hpe(client, users["admin"], sim, "hpe_nimble", "nimble-grp01")
    if setup == "node_down":
        sim.state.node_down = True
    elif setup == "update_fails":
        sim.state.update_fails = True
    elif setup == "precheck":
        group = sim.state.data["groups"][0]["id"]
        sim.state.fail = {f"POST /v1/groups/{group}/actions/software_update_precheck"}
    image = await _image(client, users["admin"], version)
    job = await _upgrade(client, users["op"], image, device_id)
    assert await _run(job["id"]) == "failed"
    t = await _target(client, users["op"], job["id"])
    assert t["step"] == step
    assert message in t["message"]
    if step == "upgrade":
        assert "Discovery after the update" in t["log"]
    else:
        assert "software_update_start" not in " ".join(sim.state.writes)
