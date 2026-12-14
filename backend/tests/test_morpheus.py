"""HPE Morpheus VM Essentials inventory over the Morpheus REST API, against
tests/morpheussim.py (paged two records at a time)."""

from app.compute.drivers import DEFAULT_PORTS
from tests import morpheussim
from tests.test_discovery import _credential, _device
from tests.test_storage import _discover_now

CRED = {
    "name": "morpheus-ro",
    "kind": "api",
    "username": morpheussim.USERNAME,
    "password": morpheussim.PASSWORD,
}
GiB = 1024**3


async def _manager(client, headers, sim, discover=True, cid=None, **extra) -> int:
    cid = cid or await _credential(client, headers, CRED)
    device = await _device(
        client,
        headers,
        **{"hostname": "hvm-mgr", **extra},
        vendor="HPE",
        device_type="hypervisor",
        api_credential_id=cid,
        api_port=sim.port,
        api_platform="hpe_morpheus",
        api_verify_tls=False,
    )
    if discover:
        run = await _discover_now(device["id"])
        assert run.status == "success", run.error
    return device["id"]


async def test_morpheus_discovery(client, admin_headers, morpheus_sim):
    r = await client.get("/api/v1/devices/api-platforms", headers=admin_headers)
    assert "hpe_morpheus" in r.json()
    assert DEFAULT_PORTS["hpe_morpheus"] == 443

    device_id = await _manager(client, admin_headers, morpheus_sim)
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert d["status"] == "online"
    assert (d["vendor"], d["model"], d["firmware_version"]) == (
        "HPE",
        "Morpheus VM Essentials",
        "8.0.5",
    )
    r = await client.get(f"/api/v1/devices/{device_id}/discovery-runs", headers=admin_headers)
    assert r.json()[0]["plugin"] == "api_hpe_morpheus"

    # Read only, and every list followed page by page.
    reqs = morpheus_sim.state.requests
    assert all(x.split()[0] == "GET" for x in reqs if not x.startswith("POST /oauth/token"))
    assert sum("/api/servers" in x and "vm=true" in x for x in reqs) == 3  # 5 VMs, 2 a page

    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert s["managers"][0]["platform"] == "hpe_morpheus"
    assert (s["clusters"], s["hosts"], s["vms"], s["vms_on"]) == (1, 3, 5, 3)

    # The Kubernetes cluster on the same appliance is not a virtualisation cluster.
    (cluster,) = (await client.get("/api/v1/compute/clusters", headers=admin_headers)).json()
    assert (cluster["name"], cluster["datacenter"], cluster["host_count"]) == (
        "hvm-prod",
        "DC-Lisboa",
        2,
    )

    hosts = {
        h["name"]: h
        for h in (await client.get("/api/v1/compute/hosts", headers=admin_headers)).json()
    }
    assert sorted(hosts) == ["hvm01.lab.local", "hvm02.lab.local", "kvm-lab.lab.local"]
    hvm01 = hosts["hvm01.lab.local"]
    assert (hvm01["cluster"], hvm01["connection_state"], hvm01["power_state"]) == (
        "hvm-prod",
        "connected",
        "on",
    )
    assert (hvm01["cpu_sockets"], hvm01["cpu_cores"], hvm01["memory_bytes"]) == (2, 64, 512 * GiB)
    assert hvm01["management_ip"] == "10.20.0.21" and hvm01["vm_count"] == 2
    # The physical NICs only (bond0 and bond0.10 are built on them), with what goes out
    # through each: the VMs' networks and the management VLAN on the bond, iSCSI on ens2f0.
    assert [(n["name"], n["mac"], n["switch"], n["vlans"], n["roles"]) for n in hvm01["nics"]] == [
        ("ens1f0", "b4:7a:f1:00:21:01", "bond0", ["10", "120"], ["management", "vm"]),
        ("ens1f1", "b4:7a:f1:00:21:01", "bond0", ["10", "120"], ["management", "vm"]),
        ("ens2f0", "b4:7a:f1:00:21:10", None, ["30"], ["iscsi"]),
    ]
    assert [
        (v["name"], v["ip"], v["vlan"], v["services"], v["uplinks"]) for v in hvm01["vmkernels"]
    ] == [
        ("bond0.10", "10.20.0.21", "10", ["management"], ["ens1f0", "ens1f1"]),
        ("ens2f0", "10.0.2.21", "30", ["iscsi"], ["ens2f0"]),
    ]
    lab = hosts["kvm-lab.lab.local"]
    assert (lab["cluster"], lab["connection_state"], lab["power_state"]) == (None, "failed", "off")

    vms = {
        v["name"]: v
        for v in (await client.get("/api/v1/compute/vms", headers=admin_headers)).json()["items"]
    }
    db = vms["db01"]
    assert (db["host"], db["cluster"], db["power_state"]) == ("hvm02.lab.local", "hvm-prod", "on")
    assert (db["cpu_count"], db["memory_bytes"]) == (16, 64 * GiB)
    assert db["datastores"] == ["gfs2-san01", "nfs-vmstore"]
    assert db["networks"] == ["Mgmt", "VLAN130-DB"]
    assert [(n["mac"], n["network"]) for n in db["nics"]] == [
        ("00:16:3e:00:03:01", "VLAN130-DB"),
        ("00:16:3e:00:03:02", "Mgmt"),
    ]
    assert db["ip_addresses"] == ["10.130.0.5"]
    assert [(x["label"], x["size_bytes"], x["datastore"]) for x in db["disks"]] == [
        ("root", 80 * GiB, "gfs2-san01"),
        ("pgdata", 500 * GiB, "nfs-vmstore"),
    ]
    assert db["tools_status"] == "agent 5.4.1"
    assert vms["win-jump"]["power_state"] == "off" and vms["win-jump"]["tools_status"] is None
    assert vms["lab-test"]["power_state"] == "suspended"
    assert (vms["lab-test"]["host"], vms["lab-test"]["cluster"]) == ("kvm-lab.lab.local", None)

    stores = {
        d["name"]: d
        for d in (await client.get("/api/v1/compute/datastores", headers=admin_headers)).json()
    }
    gfs = stores["gfs2-san01"]
    assert (gfs["kind"], gfs["capacity_bytes"], gfs["free_bytes"]) == (
        "gfs2",
        4096 * GiB,
        3072 * GiB,
    )
    assert gfs["hosts"] == ["hvm01.lab.local", "hvm02.lab.local"] and gfs["vm_count"] == 3

    nets = {
        n["name"]: n
        for n in (await client.get("/api/v1/compute/networks", headers=admin_headers)).json()
    }
    assert (nets["VLAN120-Prod"]["vlan"], nets["VLAN120-Prod"]["vm_count"]) == ("120", 2)
    assert (nets["Mgmt"]["kind"], nets["Mgmt"]["vlan"]) == ("Bridge", None)

    # A second discovery replaces the inventory.
    run = await _discover_now(device_id)
    assert run.status == "success"
    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert (s["hosts"], s["vms"]) == (3, 5)


async def test_morpheus_errors(client, admin_headers, morpheus_sim):
    bad = await _credential(client, admin_headers, {**CRED, "name": "bad", "password": "x"})
    device_id = await _manager(client, admin_headers, morpheus_sim, discover=False, cid=bad)
    run = await _discover_now(device_id)
    assert run.status == "failed"
    assert run.error == "API: login refused: incorrect user name or password"

    good = await _credential(client, admin_headers, CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="hvm-tls",
        device_type="hypervisor",
        api_credential_id=good,
        api_port=morpheus_sim.port,
        api_platform="hpe_morpheus",
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert "certificate" in run.error.lower()

    device = await _device(
        client,
        admin_headers,
        hostname="hvm-closed",
        device_type="hypervisor",
        api_credential_id=good,
        api_port=1,
        api_platform="hpe_morpheus",
        api_verify_tls=False,
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert run.error.startswith("API: cannot reach 127.0.0.1:1")
