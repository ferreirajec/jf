"""Hyper-V inventory over WinRM, against tests/winrmsim.py: a WS-Management endpoint with
NTLM that runs the real inventory script in PowerShell, with mock Hyper-V cmdlets."""

from app.compute import hyperv
from app.compute.base import HostInfo
from app.compute.drivers import DEFAULT_PORTS, driver_for
from tests import winrmsim
from tests.test_discovery import _credential, _device
from tests.test_storage import _discover_now

HV_CRED = {
    "name": "hyperv-ro",
    "kind": "api",
    "username": f"{winrmsim.DOMAIN}\\{winrmsim.USERNAME}",
    "password": winrmsim.PASSWORD,
}


async def _hyperv(client, headers, server, address, discover=True, cid=None, **extra) -> int:
    cid = cid or await _credential(client, headers, HV_CRED)
    device = await _device(
        client,
        headers,
        **{"hostname": f"hv-{address}", **extra},
        management_ip=address,
        vendor="Microsoft",
        device_type="hypervisor",
        api_credential_id=cid,
        api_port=server.port,
        api_platform="microsoft_hyperv",
        api_verify_tls=False,
    )
    if discover:
        run = await _discover_now(device["id"])
        assert run.status == "success", run.error
    return device["id"]


def test_script_goes_on_stdin():
    # A command line is limited to 8191 characters: the script is sent on standard input
    # to a short bootstrap.
    assert len(hyperv.script()) > 8191
    assert "dcm-hyperv-inventory" in hyperv.script()
    assert len(hyperv.encoded(hyperv.BOOTSTRAP)) < 1000
    assert DEFAULT_PORTS["microsoft_hyperv"] == 5986
    driver = driver_for("microsoft_hyperv", "hv01", 5986, "u", "p", True)
    assert driver.auth == "ntlm"
    assert driver.endpoint("hv01") == "https://hv01:5986/wsman"
    assert driver.endpoint("fd00::1") == "https://[fd00::1]:5986/wsman"
    driver.port = 5985
    assert driver.endpoint("hv01") == "http://hv01:5985/wsman"


def _reading(name, nodes=None, **data) -> hyperv.Reading:
    cluster = {"name": "C1", "domain": "corp.example", "nodes": nodes or [], "csvs": []}
    return hyperv.Reading(
        name,
        {"host": {"name": name, "domain": "corp.example"}, "cluster": cluster, **data},
    )


def test_unreachable_cluster_nodes():
    nodes = [
        {"name": "N1", "state": "Up"},
        {"name": "N2", "state": "Up"},
        {"name": "N3", "state": "Paused"},
    ]
    inv = hyperv.parse([_reading("N1", nodes)], ["node N2: cannot reach 10.0.0.2:5986"])
    by_ref = {h.ref: h for h in inv.hosts}
    assert by_ref["N1"].connection_state == "connected"
    assert by_ref["N2"] == HostInfo(
        name="n2.corp.example",
        ref="N2",
        datacenter="corp.example",
        cluster="C1",
        connection_state="unreachable",
    )
    assert by_ref["N3"].connection_state == "down"
    (cluster,) = inv.clusters
    assert (cluster.name, cluster.host_count, cluster.ha_enabled) == ("C1", 3, True)


def test_clixml_errors():
    err = (
        b'#< CLIXML\r\n<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/'
        b'2004/04"><S S="Error">Access is denied._x000D__x000A_</S></Objs>'
    )
    assert hyperv._clixml(err) == "Access is denied."
    assert hyperv._clixml(b"plain") == "plain"


async def test_hyperv_cluster_discovery(client, admin_headers, winrm_server):
    r = await client.get("/api/v1/devices/api-platforms", headers=admin_headers)
    assert "microsoft_hyperv" in r.json()

    # The address of either node gives the whole cluster.
    device_id = await _hyperv(client, admin_headers, winrm_server, "127.0.0.2")
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert d["status"] == "online"
    assert (d["vendor"], d["model"]) == ("Microsoft", "Hyper-V failover cluster")
    assert d["firmware_version"] == "10.0.20348"
    r = await client.get(f"/api/v1/devices/{device_id}/discovery-runs", headers=admin_headers)
    assert r.json()[0]["plugin"] == "api_microsoft_hyperv"

    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert s["managers"][0]["platform"] == "microsoft_hyperv"
    assert (s["clusters"], s["hosts"], s["vms"], s["vms_on"]) == (1, 3, 4, 2)

    (cluster,) = (await client.get("/api/v1/compute/clusters", headers=admin_headers)).json()
    assert (cluster["name"], cluster["datacenter"], cluster["host_count"]) == (
        "HVCLU01",
        "lab.local",
        3,
    )

    hosts = {
        h["name"]: h
        for h in (await client.get("/api/v1/compute/hosts", headers=admin_headers)).json()
    }
    assert sorted(hosts) == ["hv01.lab.local", "hv02.lab.local", "hv03.lab.local"]
    hv01, hv02 = hosts["hv01.lab.local"], hosts["hv02.lab.local"]
    assert hosts["hv03.lab.local"]["connection_state"] == "down"
    assert (hv01["vendor"], hv01["model"], hv01["serial_number"]) == (
        "Dell Inc.",
        "PowerEdge R750",
        "HVSRV01",
    )
    assert (hv01["cpu_sockets"], hv01["cpu_cores"], hv01["cpu_threads"]) == (2, 64, 128)
    assert hv01["hypervisor"].startswith("Microsoft Windows Server 2022 Datacenter (Hyper-V)")
    assert hv01["management_ip"] == "127.0.0.1"  # from the cluster's client network
    assert [(n["name"], n["mac"], n["speed_mbps"], n["switch"]) for n in hv01["nics"]] == [
        ("SLOT 1 Port 1", "f4:e9:d4:a1:b2:01", 25000, "vSwitch-Prod"),
        ("SLOT 1 Port 2", "f4:e9:d4:a1:b2:02", 25000, "vSwitch-Prod"),
        ("Embedded NIC 1", "f4:e9:d4:a1:b2:10", 1000, None),
    ]
    # The VLANs and roles of what goes out through the switch's uplinks: the VMs' adapters
    # and the host's own (management, live migration).
    nic = hv01["nics"][0]
    assert (nic["vlans"], nic["roles"]) == (
        ["10", "20", "120", "130"],  # 130: sql01, off, but still configured on the switch
        ["live-migration", "management", "vm"],
    )
    assert "Management (host)" in nic["portgroups"]
    assert [
        (v["name"], v["ip"], v["vlan"], v["services"], v["uplinks"]) for v in hv01["vmkernels"]
    ] == [
        (
            "vEthernet (Management)",
            "10.10.0.21",
            "10",
            ["management"],
            ["SLOT 1 Port 1", "SLOT 1 Port 2"],
        ),
        (
            "vEthernet (LiveMigration)",
            "10.10.20.21",
            "20",
            ["live-migration"],
            ["SLOT 1 Port 1", "SLOT 1 Port 2"],
        ),
    ]
    # On HV02 the switch is bound to an LBFO team: its members are the uplinks. A third NIC
    # is used on its own for iSCSI, with the VLAN set in its driver.
    assert [(n["switch"], n["link_up"]) for n in hv02["nics"]] == [
        ("vSwitch-Prod", True),
        ("vSwitch-Prod", False),
        (None, True),
    ]
    iscsi_nic = hv02["nics"][2]
    assert (iscsi_nic["name"], iscsi_nic["vlans"], iscsi_nic["roles"]) == (
        "SLOT 2 Port 1",
        ["30"],
        ["iscsi"],
    )
    assert hv02["vmkernels"][-1] == {
        "name": "SLOT 2 Port 1",
        "ip": "10.0.2.22",
        "portgroup": None,
        "vlan": "30",
        "switch": None,
        "mtu": None,
        "services": ["iscsi"],
        "uplinks": ["SLOT 2 Port 1"],
    }
    iscsi = hv02["hbas"][1]
    assert (iscsi["targets"], iscsi["bound_nics"]) == (
        ["10.0.2.11:3260", "10.0.2.12:3260"],
        ["SLOT 2 Port 1"],
    )
    assert [(a["kind"], a["wwpn"]) for a in hv01["hbas"]] == [
        ("fc", "21:00:f4:e9:d4:a1:b2:01"),
        ("fc", "21:00:f4:e9:d4:a1:b2:02"),
    ]
    assert hv02["hbas"][1]["iqn"] == "iqn.1991-05.com.microsoft:hv02.lab.local"

    vms = {
        v["name"]: v
        for v in (await client.get("/api/v1/compute/vms", headers=admin_headers)).json()["items"]
    }
    web, sql, app, dc = vms["web01"], vms["sql01"], vms["app01"], vms["dc01"]
    assert (web["host"], web["cluster"], web["power_state"]) == ("hv01.lab.local", "HVCLU01", "on")
    assert (web["guest_os"], web["guest_hostname"]) == ("Windows Server 2022", "web01.lab.local")
    assert web["ip_addresses"] == ["10.20.1.11"]  # link-local addresses left out
    assert web["memory_bytes"] == 8 * 1024**3 and web["cpu_count"] == 4
    assert web["nics"][0]["mac"] == "00:15:5d:0a:00:01"
    assert web["networks"] == ["vSwitch-Prod / VLAN 120"]
    assert web["disks"][0]["datastore"] == "Volume1" and web["disks"][0]["thin"] is True
    assert (web["provisioned_bytes"], web["used_bytes"]) == (120 * 1024**3, 40 * 1024**3)
    assert (sql["power_state"], sql["cluster"]) == ("off", None)
    assert sql["memory_bytes"] == 32 * 1024**3  # startup memory while off
    assert [(d["datastore"], d["thin"]) for d in sql["disks"]] == [
        ("hv01 D: (VMs)", False),
        ("pass-through disk", None),
    ]
    assert app["power_state"] == "suspended"
    assert app["datastores"] == ["\\\\fs01.lab.local\\vms"]
    assert app["networks"] == ["vSwitch-Prod / trunk"]
    assert dc["host"] == "hv02.lab.local" and dc["disks"][0]["thin"] is True

    stores = {
        d["name"]: d
        for d in (await client.get("/api/v1/compute/datastores", headers=admin_headers)).json()
    }
    csv = stores["Volume1"]
    assert csv["kind"] == "CSV" and csv["vm_count"] == 2
    assert csv["hosts"] == ["hv01.lab.local", "hv02.lab.local"]
    assert csv["devices"] == ["naa.600a098038304437522b4f6a5a6b7a31"]  # the FC LUN under it
    smb = stores["\\\\fs01.lab.local\\vms"]
    assert (smb["kind"], smb["remote_host"], smb["remote_path"]) == ("SMB", "fs01.lab.local", "vms")
    assert stores["hv01 C: (OS)"]["kind"] == "local" and stores["hv01 C: (OS)"]["devices"] == []
    assert "hv01 E:" not in " ".join(stores)  # CD-ROM drives are not datastores

    nets = {
        n["name"]: n
        for n in (await client.get("/api/v1/compute/networks", headers=admin_headers)).json()
    }
    assert nets["vSwitch-Prod"]["kind"] == "external"
    assert nets["vSwitch-Prod"]["hosts"] == ["hv01.lab.local", "hv02.lab.local"]
    assert nets["Internal"]["kind"] == "internal"
    assert (
        nets["vSwitch-Prod / VLAN 120"]["vlan"],
        nets["vSwitch-Prod / VLAN 120"]["vm_count"],
    ) == (
        "120",
        1,
    )
    assert nets["vSwitch-Prod / trunk"]["vlan"] == "100-110,120"


async def test_hyperv_standalone(client, admin_headers, winrm_server):
    device_id = await _hyperv(client, admin_headers, winrm_server, "127.0.0.3")
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert d["model"] == "Hyper-V"
    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert (s["clusters"], s["hosts"], s["vms"]) == (0, 1, 1)
    (host,) = (await client.get("/api/v1/compute/hosts", headers=admin_headers)).json()
    assert (host["name"], host["datacenter"], host["cluster"]) == ("HV10", None, None)
    (vm,) = (await client.get("/api/v1/compute/vms", headers=admin_headers)).json()["items"]
    assert (vm["name"], vm["power_state"], vm["datastores"]) == ("lab01", "suspended", ["HV10 C:"])


async def test_hyperv_errors(client, admin_headers, winrm_server):
    bad = await _credential(client, admin_headers, {**HV_CRED, "name": "bad", "password": "x"})
    device_id = await _hyperv(
        client, admin_headers, winrm_server, "127.0.0.1", discover=False, cid=bad
    )
    run = await _discover_now(device_id)
    assert run.status == "failed"
    assert run.error == "API: login refused: incorrect user name or password"

    good = await _credential(client, admin_headers, HV_CRED)
    device_id = await _hyperv(
        client, admin_headers, winrm_server, "127.0.0.4", discover=False, cid=good
    )
    run = await _discover_now(device_id)
    assert run.status == "failed"
    assert (
        run.error == "API: 127.0.0.4: the Hyper-V PowerShell module is not installed on this host"
    )

    device = await _device(
        client,
        admin_headers,
        hostname="hv-tls",
        device_type="hypervisor",
        api_credential_id=good,
        api_port=winrm_server.port,
        api_platform="microsoft_hyperv",
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert "certificate" in run.error.lower()

    device = await _device(
        client,
        admin_headers,
        hostname="hv-closed",
        device_type="hypervisor",
        api_credential_id=good,
        api_port=1,
        api_platform="microsoft_hyperv",
        api_verify_tls=False,
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert run.error.startswith("API: cannot reach 127.0.0.1:1")
