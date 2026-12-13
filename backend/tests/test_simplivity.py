"""HPE SimpliVity federations through the REST API of an OVC, against tests/simplivitysim.py,
and the HCI checks: versions, Arbiter, virtual controllers, federation and storage."""

from sqlalchemy import select

from app.alerts.evaluation import evaluate_alerts
from app.compute import hci
from app.compute.drivers import DEFAULT_PORTS
from app.db.session import SessionLocal
from app.models import Alert
from tests import simplivitysim
from tests.test_discovery import _credential, _device
from tests.test_morpheus import _manager as _morpheus
from tests.test_storage import _discover_now

CRED = {
    "name": "svt-ro",
    "kind": "api",
    "username": simplivitysim.USERNAME,
    "password": simplivitysim.PASSWORD,
}
TiB = 1024**4


async def _federation(client, headers, sim, discover=True, cid=None, **extra) -> int:
    cid = cid or await _credential(client, headers, CRED)
    device = await _device(
        client,
        headers,
        **{"hostname": "svt-ovc", **extra},
        vendor="HPE",
        device_type="hypervisor",
        api_credential_id=cid,
        api_port=sim.port,
        api_platform="hpe_simplivity",
        api_verify_tls=False,
    )
    if discover:
        run = await _discover_now(device["id"])
        assert run.status == "success", run.error
    return device["id"]


async def test_simplivity_discovery(client, admin_headers, simplivity_sim, morpheus_sim):
    r = await client.get("/api/v1/devices/api-platforms", headers=admin_headers)
    assert "hpe_simplivity" in r.json()
    assert DEFAULT_PORTS["hpe_simplivity"] == 443

    # The nodes of SVT-Lisboa are the HPE VM Essentials hosts of the Morpheus simulator.
    await _morpheus(client, admin_headers, morpheus_sim)
    device_id = await _federation(client, admin_headers, simplivity_sim)
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert d["status"] == "online"
    # The lowest OmniStack version, so firmware baselines apply to the federation.
    assert (d["vendor"], d["model"], d["firmware_version"]) == ("HPE", "SimpliVity", "4.1.3.220")
    r = await client.get(f"/api/v1/devices/{device_id}/discovery-runs", headers=admin_headers)
    assert r.json()[0]["plugin"] == "api_hpe_simplivity"

    # Read only, every list followed page by page.
    reqs = simplivity_sim.state.requests
    assert all(x.startswith("GET ") for x in reqs if not x.startswith("POST /api/oauth/token"))
    assert sum(x.startswith("GET /api/datastores?") for x in reqs) == 2  # 4 datastores, 2 a page
    assert all("show_optional_fields=true" in x for x in reqs if "/api/hosts?" in x)

    # A federation is not a virtualisation manager of the compute summary.
    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert [m["platform"] for m in s["managers"]] == ["hpe_morpheus"]

    o = (await client.get("/api/v1/compute/hci", headers=admin_headers)).json()
    (fed,) = o["federations"]
    assert (fed["device_id"], fed["hostname"], fed["clusters"], fed["hosts"]) == (
        device_id,
        "svt-ovc",
        2,
        4,
    )
    assert fed["versions"] == ["4.1.3.220", "4.2.1.410"]

    clusters = {c["name"]: c for c in o["clusters"]}
    lis, por = clusters["SVT-Lisboa"], clusters["SVT-Porto"]
    assert lis["members"] == ["hvm01.lab.local", "hvm02.lab.local"]
    assert (lis["arbiter_address"], lis["arbiter_connected"]) == ("10.20.0.50", True)
    assert (lis["allocated_bytes"], lis["used_bytes"]) == (40 * TiB, 16 * TiB)
    assert (lis["efficiency_ratio"], lis["datacenter"], lis["federation"]) == (
        "3.1 : 1",
        "DC-Lisboa",
        "svt-ovc",
    )
    assert (por["version"], por["arbiter_connected"]) == ("4.1.3.220", False)

    hosts = {h["name"]: h for h in o["hosts"]}
    assert sorted(hosts) == [
        "hvm01.lab.local",
        "hvm02.lab.local",
        "svt-por01.lab.local",
        "svt-por02.lab.local",
    ]
    hvm01 = hosts["hvm01.lab.local"]
    assert (hvm01["cluster"], hvm01["version"], hvm01["state"]) == (
        "SVT-Lisboa",
        "4.2.1.410",
        "ALIVE",
    )
    assert hvm01["virtual_controller_name"] == "OmniStackVC-10-20-0-21"
    assert (hvm01["serial_number"], hvm01["raid_status"], hvm01["battery_status"]) == (
        "CZJ0410A01",
        "GREEN",
        "GREEN",
    )
    # Matched with the HPE VM Essentials host; the Porto nodes have no compute host.
    assert hvm01["compute_host"] == "hvm01.lab.local" and hvm01["compute_host_id"]
    assert hosts["svt-por01.lab.local"]["compute_host"] is None
    # Each drive once, although listed in two drive sets.
    disks = hosts["svt-por01.lab.local"]["disks"]
    assert [x["slot"] for x in disks] == [1, 2, 3, 4]
    assert (disks[2]["status"], disks[2]["life_remaining"]) == ("Failed", 0)
    assert hosts["svt-por02.lab.local"]["disks"][1]["life_remaining"] == 8

    stores = {s["name"]: s for s in o["datastores"]}
    assert sorted(stores) == ["DS-Lisboa-01", "DS-Porto-01", "DS-Scratch"]  # not the deleted
    assert (stores["DS-Scratch"]["cluster"], stores["DS-Scratch"]["single_replica"]) == (
        "SVT-Porto",
        True,
    )

    checks = {(f["severity"], f["check"]) for f in fed["checks"]}
    assert {
        ("error", "arbiter-down:SVT-Porto"),
        ("error", "ovc:svt-por02.lab.local"),
        ("error", "disk:svt-por01.lab.local:3"),
        ("warning", "version-federation"),
        ("warning", "version-host:svt-por01.lab.local"),
        ("warning", "upgrade-uncommitted:svt-por01.lab.local"),
        ("warning", "cap:SVT-Porto"),
        ("warning", "single-replica:DS-Scratch"),
        ("warning", "disk-life:svt-por02.lab.local:2"),
        ("ok", "arbiter"),
        ("ok", "cap"),
    } <= checks
    assert (fed["errors"], fed["warnings"]) == (3, 6)
    # Worst first.
    order = [f["severity"] for f in fed["checks"]]
    assert order == sorted(order, key=["error", "warning", "ok"].index)

    r = await client.get(
        "/api/v1/compute/hci", params={"device_id": device_id + 1000}, headers=admin_headers
    )
    assert r.json()["federations"] == [] and r.json()["hosts"] == []


async def test_simplivity_alerts_and_rediscovery(client, admin_headers, simplivity_sim):
    device_id = await _federation(client, admin_headers, simplivity_sim)
    async with SessionLocal() as db:
        await evaluate_alerts(db)
        alerts = {
            a.key: a for a in (await db.scalars(select(Alert).where(Alert.category == "hci"))).all()
        }
    arbiter = alerts[f"hci:{device_id}:arbiter-down:SVT-Porto"]
    assert (arbiter.severity, arbiter.device_id) == ("critical", device_id)
    assert arbiter.title == "SimpliVity cluster SVT-Porto: the Arbiter 10.30.0.50 is not connected"
    assert alerts[f"hci:{device_id}:cap:SVT-Porto"].severity == "warning"
    assert len(alerts) == 9

    # The Arbiter is back and the controller alive: the next discovery and evaluation
    # resolve those alerts; the rows are replaced, not added.
    state = simplivity_sim.state
    state.clusters[1]["arbiter_connected"] = True
    state.hosts[3]["state"] = "ALIVE"
    run = await _discover_now(device_id)
    assert run.status == "success"
    async with SessionLocal() as db:
        await evaluate_alerts(db)
        rows = (await db.scalars(select(Alert).where(Alert.category == "hci"))).all()
        open_ = {a.key for a in rows if a.status in ("open", "acknowledged")}
    assert f"hci:{device_id}:arbiter-down:SVT-Porto" not in open_
    assert f"hci:{device_id}:ovc:svt-por02.lab.local" not in open_
    assert len(open_) == 7
    o = (await client.get("/api/v1/compute/hci", headers=admin_headers)).json()
    assert len(o["hosts"]) == 4 and len(o["clusters"]) == 2

    # Deleting the device deletes its federation.
    r = await client.delete(f"/api/v1/devices/{device_id}", headers=admin_headers)
    assert r.status_code == 204
    o = (await client.get("/api/v1/compute/hci", headers=admin_headers)).json()
    assert o == {"federations": [], "clusters": [], "hosts": [], "datastores": []}


async def test_simplivity_errors(client, admin_headers, simplivity_sim):
    bad = await _credential(client, admin_headers, {**CRED, "name": "bad", "password": "x"})
    device_id = await _federation(client, admin_headers, simplivity_sim, discover=False, cid=bad)
    run = await _discover_now(device_id)
    assert run.status == "failed"
    assert run.error == "API: login refused: incorrect user name or password"

    good = await _credential(client, admin_headers, CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="svt-tls",
        device_type="hypervisor",
        api_credential_id=good,
        api_port=simplivity_sim.port,
        api_platform="hpe_simplivity",
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed" and "certificate" in run.error.lower()

    # A node whose hardware cannot be read is still inventoried, with a warning.
    del simplivity_sim.state.hardware["h-lis-02"]
    device_id = await _federation(
        client, admin_headers, simplivity_sim, cid=good, hostname="svt-ovc2"
    )
    o = (
        await client.get(
            "/api/v1/compute/hci", params={"device_id": device_id}, headers=admin_headers
        )
    ).json()
    host = next(h for h in o["hosts"] if h["name"] == "hvm02.lab.local")
    assert host["hardware_error"] == "GET /hosts/h-lis-02/hardware: HTTP 404"
    assert any(
        f["check"] == "hw-read:hvm02.lab.local" and f["severity"] == "warning"
        for f in o["federations"][0]["checks"]
    )

    r = await client.get("/api/v1/compute/hci")
    assert r.status_code == 401


def test_checks_healthy_and_two_node_without_arbiter():
    cluster = hci.HciCluster(
        name="C1",
        version="4.2.1",
        members=["a", "b"],
        arbiter_address="10.0.0.9",
        arbiter_connected=True,
        allocated_bytes=100,
        used_bytes=50,
        efficiency_ratio="2 : 1",
    )
    hosts = [
        hci.HciHost(name=n, cluster="C1", version="4.2.1", state="ALIVE", hardware_status="GREEN")
        for n in ("a", "b")
    ]
    stores = [hci.HciDatastore(name="DS", cluster="C1", single_replica=False)]
    findings = hci.checks([cluster], hosts, stores)
    assert {f.severity for f in findings} == {"ok"}
    assert {f.area for f in findings} == {
        "version",
        "arbiter",
        "controller",
        "federation",
        "storage",
        "hardware",
    }

    # Two nodes, no Arbiter and nothing said about it: required.
    lonely = hci.HciCluster(name="C2", version="4.2.1", members=["a", "b"])
    (f,) = [f for f in hci.checks([lonely], hosts, []) if f.area == "arbiter"]
    assert (f.severity, f.check) == ("error", "arbiter-missing:C2")

    # Upgrade failed; single-node cluster; capacity over the critical threshold.
    one = hci.HciCluster(
        name="C3", version="4.2.1", members=["a"], allocated_bytes=100, used_bytes=98
    )
    node = hci.HciHost(name="a", cluster="C3", version="4.2.1", upgrade_state="FAILED")
    got = {(f.severity, f.check) for f in hci.checks([one], [node], [])}
    assert {
        ("error", "upgrade-failed:a"),
        ("warning", "single-node:C3"),
        ("error", "cap:C3"),
        ("ok", "arbiter"),
    } <= got


def test_version_helpers():
    assert hci.version_key("Release 4.1.3.220") == (4, 1, 3, 220)
    assert hci.lowest_version(["4.2.1.410", None, "4.1.10.1", "4.1.3.220"]) == "4.1.3.220"
    assert hci.lowest_version([None]) is None
