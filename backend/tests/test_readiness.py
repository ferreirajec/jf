"""Read-only checks of an ONTAP cluster before an update (app.storage.readiness)."""

# ruff: noqa: F811  (the fixtures imported from test_storage are parameters below)

import pytest

from app.storage import readiness
from app.storage import upgrade as ontap_upgrade
from app.storage.ontap import OntapDriver
from app.storage.readiness import ERROR, WARNING, check_readiness
from tests.test_ontap_upgrade import _image, _target, _upgrade, sim  # noqa: F401
from tests.test_storage import _array, _run, queued_jobs, users  # noqa: F401

SQL_HOST = "iqn.1991-05.com.microsoft:sql01"


async def _report(sim):
    async with OntapDriver("127.0.0.1", sim.port, "admin", "netapp123!", False) as driver:
        return await check_readiness(driver)


def _found(report, status, text):
    return [c for c in report.checks if c.status == status and text in c.detail]


def _lif(sim, name):
    return next(lif for lif in sim.state.lifs if lif["name"] == name)


async def test_healthy_cluster(ontap_sim):
    report = await _report(ontap_sim)
    assert report.ready
    assert report.summary() == "no errors or warnings"
    areas = {c.area for c in report.checks}
    assert {"Cluster", "HA", "Aggregates", "Network", "SAN paths", "Disks"} <= areas
    assert _found(report, "ok", "ontap-lab-01 ×2, ontap-lab-02 ×2")
    assert _found(report, "info", "multipath -ll")


@pytest.mark.parametrize(
    ("change", "status", "text"),
    [
        (
            lambda s: s.nodes[0]["ha"]["takeover"].update(state="in_takeover"),
            ERROR,
            "ontap-lab-01 has taken over its partner",
        ),
        (
            lambda s: s.nodes[1]["ha"]["takeover"].update(
                state="not_possible", failure={"message": "partner not ready"}
            ),
            ERROR,
            "takeover not possible: partner not ready",
        ),
        (
            lambda s: s.nodes[1]["ha"]["giveback"].update(state="failed"),
            ERROR,
            "ontap-lab-02: giveback failed",
        ),
        (lambda s: s.nodes[0]["ha"].update(enabled=False), ERROR, "storage failover is disabled"),
        (
            lambda s: s.nodes[0]["ha"]["interconnect"].update(state="down"),
            ERROR,
            "HA interconnect down",
        ),
        (lambda s: s.nodes[1].update(state="down"), ERROR, "node ontap-lab-02 is down"),
        (
            lambda s: s.nodes[0]["service_processor"].update(state="offline"),
            WARNING,
            "service processor offline",
        ),
        (
            lambda s: next(iter(s.aggregates.values()))["node"].update(name="ontap-lab-02"),
            ERROR,
            "the giveback is not complete",
        ),
        (
            lambda s: next(iter(s.aggregates.values())).update(state="offline"),
            ERROR,
            "aggr1_n1 is offline",
        ),
        (lambda s: s.disks[3].update(state="broken"), WARNING, "1 failed disk: 1.0.3"),
        (lambda s: s.disks[4].update(state="reconstructing"), ERROR, "RAID reconstruction"),
        (
            lambda s: s.lifs[1].update(state="down"),
            ERROR,
            "1 LIF down: svm_nfs:nfs_lif1",
        ),
        (
            lambda s: s.lifs[1]["location"].update(
                is_home=False, node={"name": "ontap-lab-02"}, port={"name": "e0c"}
            ),
            WARNING,
            "not on the home port: nfs_lif1 on ontap-lab-02:e0c",
        ),
        (
            lambda s: s.lifs[2]["location"].update(failover="home_port_only"),
            WARNING,
            "NAS LIF(s) that do not fail over: svm_nfs:nfs_lif2",
        ),
        (
            lambda s: [
                p.update(state="down")
                for p in s.ports
                if p["node"]["name"] == "ontap-lab-02" and p["name"] in ("e0c", "e0M")
            ],
            ERROR,
            "no port up on the HA partner in their broadcast domain: svm_nfs:nfs_lif1",
        ),
        (
            lambda s: s.ports[0].update(state="down"),
            ERROR,
            "cluster port(s) down: ontap-lab-01:e0a",
        ),
        (
            lambda s: s.cifs_sessions.append(
                {
                    "svm": {"name": "svm_nfs"},
                    "client_ip": "10.1.1.5",
                    "continuous_availability": "unavailable",
                }
            ),
            WARNING,
            "1 SMB session without continuous availability (10.1.1.5)",
        ),
        (
            lambda s: s.snapmirror.append(
                {
                    "source": {"path": "svm_nfs:home"},
                    "destination": {"path": "dr:home_dst"},
                    "healthy": False,
                    "transfer": {"state": "transferring"},
                }
            ),
            WARNING,
            "transfer(s) under way: dr:home_dst",
        ),
        (
            lambda s: s.events.append(
                {
                    "time": "2999-01-01T00:00:00Z",
                    "message": {"name": "disk.outOfService", "severity": "alert"},
                }
            ),
            WARNING,
            "1 emergency/alert event in the last 24 h: disk.outOfService ×1",
        ),
        (lambda s: s.autosupport.update(enabled=False), WARNING, "AutoSupport is off"),
    ],
)
async def test_findings(ontap_sim, change, status, text):
    change(ontap_sim.state)
    report = await _report(ontap_sim)
    assert _found(report, status, text), report.text()
    assert report.ready == (status != ERROR)


async def test_old_events_and_other_severities_are_ignored(ontap_sim):
    ontap_sim.state.events += [
        {"time": "2001-01-01T00:00:00Z", "message": {"name": "old", "severity": "alert"}},
        {"time": "2999-01-01T00:00:00Z", "message": {"name": "info", "severity": "notice"}},
    ]
    assert (await _report(ontap_sim)).summary() == "no errors or warnings"


async def test_san_paths(ontap_sim):
    state = ontap_sim.state
    # The host lost its sessions through node 2: no access while node 1 is taken over.
    state.iscsi_sessions = [
        s
        for s in state.iscsi_sessions
        if not s["connections"][0]["interface"]["name"].startswith("iscsi_n2")
    ]
    report = await _report(ontap_sim)
    assert not report.ready
    assert _found(
        report,
        ERROR,
        f"{SQL_HOST} (svm_san/sql_hosts): paths only through ontap-lab-01 ×2, "
        "none through ontap-lab-02",
    )

    # One path per node: works, but no redundancy.
    state.reset()
    state.iscsi_sessions = [
        s for s in state.iscsi_sessions if s["connections"][0]["interface"]["name"].endswith("_a")
    ]
    report = await _report(ontap_sim)
    assert report.ready
    assert _found(report, WARNING, "ontap-lab-01 ×1, ontap-lab-02 ×1; one path to a node")

    # Not logged in at all (host off?).
    state.reset()
    state.iscsi_sessions = []
    report = await _report(ontap_sim)
    assert report.ready
    assert _found(report, WARNING, f"{SQL_HOST} (svm_san/sql_hosts): no session or login")

    # Nothing mapped: nothing to check.
    state.reset()
    state.maps = []
    assert _found(await _report(ontap_sim), "info", "no LUN is mapped")


async def test_lun_owner_from_the_volume(ontap_sim, monkeypatch):
    """Older ONTAP without lun.node in the LUN maps: LUN -> volume -> aggregate -> node."""
    real = readiness.Context.records

    async def records(self, path, fields, **params):
        rows = await real(self, path, fields, **params)
        if path == "/api/protocols/san/lun-maps":
            rows = [{**m, "lun": {"name": m["lun"]["name"]}} for m in rows]
        return rows

    monkeypatch.setattr(readiness.Context, "records", records)
    ontap_sim.state.iscsi_sessions.pop()  # still two paths through node 1, one through node 2
    report = await _report(ontap_sim)
    assert _found(report, WARNING, "ontap-lab-01 ×2, ontap-lab-02 ×1")


async def test_what_cannot_be_read(ontap_sim, monkeypatch):
    real = readiness.Context.records

    async def records(self, path, fields, **params):
        if path in ("/api/snapmirror/relationships", "/api/network/ip/interfaces"):
            from app.storage.base import StorageError

            raise StorageError(f"GET {path}: not supported (HTTP 404)")
        return await real(self, path, fields, **params)

    monkeypatch.setattr(readiness.Context, "records", records)
    report = await _report(ontap_sim)
    # An optional area becomes a warning, an essential one an error.
    assert _found(report, WARNING, "could not be checked: GET /api/snapmirror")
    assert [c.area for c in report.errors] == ["Network"]


def test_command_line(ontap_sim, monkeypatch, capsys):
    monkeypatch.setenv("ONTAP_PASSWORD", "netapp123!")
    args = ["127.0.0.1", "--port", str(ontap_sim.port), "--insecure"]
    assert readiness.main(args) == 0
    out = capsys.readouterr().out
    assert "[ok] HA: storage failover enabled" in out
    assert out.rstrip().endswith("READY: no errors or warnings")

    ontap_sim.state.nodes[0]["ha"]["takeover"]["state"] = "in_takeover"
    assert readiness.main(args) == 1
    assert "NOT READY: 1 error(s)" in capsys.readouterr().out

    monkeypatch.setenv("ONTAP_PASSWORD", "wrong")
    assert readiness.main(args) == 2
    assert "refused the login" in capsys.readouterr().err


async def test_api(client, users, ontap_sim):
    array = await _array(client, users["admin"], ontap_sim)
    url = f"/api/v1/storage/systems/{array}/readiness"
    r = await client.post(url, headers=users["view"])
    assert r.status_code == 403
    r = await client.post(url, headers=users["op"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ready"] is True
    assert body["hostname"] == "ontap-lab"
    assert {"area": "AutoSupport", "status": "ok", "detail": "AutoSupport on"} in body["checks"]

    ontap_sim.state.lifs[1]["state"] = "down"
    body = (await client.post(url, headers=users["stor"])).json()
    assert body["ready"] is False
    assert body["summary"] == "1 error(s), 0 warning(s)"

    ontap_sim.state.lifs[1]["state"] = "up"
    from tests.test_discovery import _device

    switch = await _device(client, users["admin"], hostname="sw1")
    r = await client.post(f"/api/v1/storage/systems/{switch['id']}/readiness", headers=users["op"])
    assert r.status_code == 422
    assert (
        await client.post("/api/v1/storage/systems/999/readiness", headers=users["op"])
    ).status_code == 404


async def test_update_refused_when_not_ready(client, users, sim, queued_jobs):
    sim.state.nodes[1]["ha"]["giveback"]["state"] = "failed"
    array = await _array(client, users["admin"], sim)
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, array, comment="CHG-1")
    await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["stor"], json={})
    assert await _run(job["id"]) == "failed"
    t = await _target(client, users["op"], job["id"])
    assert t["step"] == "pre-checks"
    assert t["message"] == "storage not ready for the update: HA: ontap-lab-02: giveback failed"
    assert "[error] HA: ontap-lab-02: giveback failed" in t["log"]
    assert sim.state.requests == []  # nothing changed on the array


async def test_problems_after_the_update(client, users, sim, queued_jobs, monkeypatch):
    real = ontap_upgrade.check_readiness
    calls = []

    async def check(driver, fabrics=None):
        calls.append(1)
        if len(calls) > 1:  # after the update: an aggregate left on the partner
            next(iter(sim.state.aggregates.values()))["node"]["name"] = "ontap-lab-02"
        return await real(driver, fabrics)

    monkeypatch.setattr(ontap_upgrade, "check_readiness", check)
    array = await _array(client, users["admin"], sim)
    image = await _image(client, users["admin"])
    job = await _upgrade(client, users["op"], image, array, comment="CHG-2")
    await client.post(f"/api/v1/jobs/{job['id']}/approve", headers=users["stor"], json={})
    assert await _run(job["id"]) == "failed"
    t = await _target(client, users["op"], job["id"])
    assert t["message"].startswith(
        "updated from 9.14.1P3 to 9.15.1, but the health checks after the update found "
        "problems: Aggregates: aggr1_n1 is on ontap-lab-02"
    )
    assert (t["version_before"], t["version_after"]) == ("9.14.1P3", "9.15.1")
    assert len(calls) == 1 + 5  # checked again until the attempts ran out
    assert "Discovery after the update: success" in t["log"]


async def test_degraded_scenario(ontap_sim):
    ontap_sim.state.degrade()
    report = await _report(ontap_sim)
    assert [c.area for c in report.errors] == ["SAN paths"]
    assert {c.area for c in report.warnings} == {"Disks", "Network", "SMB"}
