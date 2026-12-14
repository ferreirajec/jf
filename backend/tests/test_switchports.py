"""Switch port VLAN configuration and MAC address tables: parsing (IOS, NX-OS, EOS),
discovery over SSH, the VLAN checks against the hypervisor hosts' NICs, the MAC-table
fallback when there is no CDP/LLDP, and the alert."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.alerts.evaluation import evaluate_alerts
from app.compute.base import ComputeInventory, HostInfo, HostNic, NicPeer
from app.compute.service import store_compute
from app.db.session import SessionLocal
from app.models import Device, DeviceNeighbor, MacEntry, SwitchPort
from app.plugins.switchport import parse_mac_table, parse_switchports
from app.vlans import contains, normalize, port_issues, tagged, vlan_id
from tests.test_discovery import _credential, _device, _discover
from tests.test_ssh import SSH_PASSWORD_CRED

DATA = Path(__file__).resolve().parent / "sshdata"


def _read(platform: str, name: str) -> str:
    return (DATA / platform / f"{name}.txt").read_text()


# --- VLAN lists ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("ALL", "1-4094"),
        ("1-4094", "1-4094"),
        ("none", ""),
        (None, ""),
        ("20, 10,11-12", "10-12,20"),
        ("10,20,\n     30-31,32", "10,20,30-32"),
        ("5-3,9999", "3-5"),
    ],
)
def test_normalize(expr, expected):
    assert normalize(expr) == expected


def test_vlan_helpers():
    assert contains("10,20,100-110", 105)
    assert not contains("10,20,100-110", 30)
    assert not contains("", 1)
    assert vlan_id("10 (MGMT)") == 10
    assert vlan_id("none") is None
    assert tagged(["10", "trunk", "0-4094", "0", "120", "10"]) == [10, 120]


def test_port_issues():
    trunk = ("trunk", None, 1, "10,20")
    assert port_issues(["10", "20"], *trunk) == []
    assert port_issues(["10", "30"], *trunk) == [
        "VLAN 30 not allowed on the trunk (allowed: 10,20)"
    ]
    assert port_issues(["10"], "trunk", None, 10, "10,20") == [
        "VLAN 10 is the trunk's native VLAN: the switch sends it untagged, but the host tags it"
    ]
    assert port_issues(["30"], "access", 30, None, None) == [
        "host tags VLAN 30 but the switch port is an access port (VLAN 30, untagged)"
    ]
    # Untagged (no VLAN on the port group) or no switch data: nothing to compare.
    assert port_issues([], "access", 30, None, None) == []
    assert port_issues(["30"], None, None, None, None) == []
    assert port_issues(["30"], "routed", None, None, None) == [
        "the switch port is a routed port (no switchport)"
    ]


# --- parsing ------------------------------------------------------------------------------


def test_parse_nxos_switchport():
    ports = {p.name: p for p in parse_switchports(_read("cisco_nxos", "show_interface_switchport"))}
    assert list(ports) == [
        "Ethernet1/11",
        "Ethernet1/12",
        "Ethernet1/31",
        "Ethernet1/32",
        "Ethernet1/49",
        "mgmt0",
    ]
    p = ports["Ethernet1/11"]
    assert (p.mode, p.access_vlan, p.native_vlan, p.allowed_vlans) == (
        "trunk",
        None,
        10,
        "10,20,100,110",
    )
    p = ports["Ethernet1/32"]
    assert (p.mode, p.access_vlan, p.native_vlan, p.allowed_vlans) == ("access", 30, None, None)
    assert ports["Ethernet1/49"].allowed_vlans == "1-4094"
    assert ports["mgmt0"].mode == "routed"


def test_parse_eos_switchport():
    ports = {
        p.name: p for p in parse_switchports(_read("arista_eos", "show_interfaces_switchport"))
    }
    assert ports["Et11"].allowed_vlans == "10,20,100,110"
    assert ports["Et11"].native_vlan == 10
    assert (ports["Et32"].mode, ports["Et32"].access_vlan) == ("access", 31)
    assert ports["Et49/1"].allowed_vlans == "1-4094"


def test_parse_ios_switchport():
    ports = {p.name: p for p in parse_switchports(_read("cisco_ios", "show_interfaces_switchport"))}
    gi1 = ports["Gi1/0/1"]
    assert (gi1.mode, gi1.access_vlan, gi1.voice_vlan) == ("access", 10, 200)
    # Operationally down: the administrative mode; the VLAN list wraps onto a second line.
    gi2 = ports["Gi1/0/2"]
    assert gi2.mode == "trunk"
    assert gi2.allowed_vlans.endswith("180,190,200,210-220")
    assert (ports["Te1/1/1"].native_vlan, ports["Te1/1/1"].allowed_vlans) == (999, "1-4094")


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        # Supervisor / router and CPU entries are the switch's own.
        ("cisco_nxos", 7),
        ("arista_eos", 5),
        ("cisco_ios", 3),
    ],
)
def test_parse_mac_tables(platform, expected):
    entries = parse_mac_table(platform, _read(platform, "show_mac_address-table"))
    assert len(entries) == expected
    assert all(e.mac.count(":") == 5 and e.port for e in entries)


def test_parse_mac_table_unreadable():
    assert parse_mac_table("cisco_nxos", "") == []
    assert parse_mac_table("cisco_nxos", "garbage\nlines") == []


# --- discovery over SSH -------------------------------------------------------------------


async def test_ssh_discovery_reads_switchports(client, admin_headers, ssh_sim, queued_runs):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="lab-nx-01",
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_nxos"],
        ssh_platform="cisco_nxos",
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "success"
    url = f"/api/v1/devices/{device['id']}"
    ports = (await client.get(f"{url}/switchports", headers=admin_headers)).json()
    assert [p["name"] for p in ports][:2] == ["Ethernet1/11", "Ethernet1/12"]
    eth11 = ports[0]
    assert (eth11["mode"], eth11["native_vlan"], eth11["allowed_vlans"], eth11["mac_count"]) == (
        "trunk",
        10,
        "10,20,100,110",
        2,
    )
    macs = (await client.get(f"{url}/mac-table", headers=admin_headers)).json()
    assert len(macs) == 7
    assert macs[0] == {"mac": "b4:7a:f1:00:01:00", "port": "Eth1/11", "vlan": 10, "static": False}

    # A second discovery replaces what was stored.
    await _discover(client, admin_headers, device["id"], queued_runs)
    assert len((await client.get(f"{url}/mac-table", headers=admin_headers)).json()) == 7


async def test_mds_does_not_read_switchports(client, admin_headers, ssh_sim, queued_runs):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="fabB-mds01",
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_mds"],
        ssh_platform="cisco_mds",
    )
    assert (await _discover(client, admin_headers, device["id"], queued_runs))["status"] == (
        "success"
    )
    url = f"/api/v1/devices/{device['id']}"
    assert (await client.get(f"{url}/switchports", headers=admin_headers)).json() == []


# --- checks against the hosts --------------------------------------------------------------


async def _scenario(client, headers) -> dict:
    ids = {}
    for name, ip in (("leaf-a", "10.1.0.1"), ("leaf-b", "10.1.0.2"), ("spine", "10.1.0.9")):
        ids[name] = (
            await _device(client, headers, hostname=name, management_ip=ip, device_type="switch")
        )["id"]
    manager = await _device(
        client,
        headers,
        hostname="vc01",
        management_ip="10.1.5.5",
        vendor="VMware",
        device_type="hypervisor",
        api_platform="vmware_vcenter",
    )
    ids["manager"] = manager["id"]
    host = HostInfo(
        name="esx01.lab.local",
        cluster="prod",
        connection_state="connected",
        power_state="on",
        nics=[
            # CDP from the host; the trunk lacks VLAN 110.
            HostNic(
                name="vmnic0",
                mac="b4:7a:f1:00:01:00",
                link_up=True,
                peer=NicPeer(protocol="cdp", system="leaf-a", port="Ethernet1/11"),
                vlans=["10", "20", "110"],
                roles=["vm"],
            ),
            # No CDP/LLDP: found in leaf-b's MAC table (leaf-a learns it on its uplink).
            HostNic(name="vmnic1", mac="b4:7a:f1:00:01:01", link_up=True, vlans=["20"]),
            # Plugged into an access port but tagging VLAN 31.
            HostNic(
                name="vmnic2",
                mac="b4:7a:f1:00:01:02",
                link_up=True,
                peer=NicPeer(protocol="lldp", system="leaf-b", port="Et32"),
                vlans=["31"],
                roles=["iscsi"],
            ),
            HostNic(name="vmnic3", mac="b4:7a:f1:00:01:03", link_up=False),
        ],
    )
    async with SessionLocal() as db:
        await store_compute(
            db, await db.get(Device, ids["manager"]), ComputeInventory(hosts=[host])
        )
        a, b = ids["leaf-a"], ids["leaf-b"]
        db.add_all(
            [
                DeviceNeighbor(
                    device_id=a,
                    local_port="Ethernet1/49",
                    remote_system_name="spine",
                    remote_port="Ethernet1/1",
                    remote_device_id=ids["spine"],
                    protocol="lldp",
                ),
                SwitchPort(
                    device_id=a,
                    name="Ethernet1/11",
                    mode="trunk",
                    native_vlan=1,
                    allowed_vlans="10,20,100",
                ),
                SwitchPort(device_id=a, name="Ethernet1/49", mode="trunk", allowed_vlans="1-4094"),
                SwitchPort(device_id=b, name="Ethernet11", mode="trunk", allowed_vlans="10,20"),
                SwitchPort(device_id=b, name="Ethernet32", mode="access", access_vlan=31),
                MacEntry(device_id=a, mac="b4:7a:f1:00:01:00", port="Eth1/11", vlan=10),
                MacEntry(device_id=a, mac="b4:7a:f1:00:01:01", port="Eth1/49", vlan=20),
                MacEntry(device_id=b, mac="b4:7a:f1:00:01:01", port="Et11", vlan=20),
            ]
        )
        await db.commit()
    return ids


async def test_vlan_checks_and_mac_fallback(client, admin_headers):
    ids = await _scenario(client, admin_headers)
    rows = (
        await client.get("/api/v1/compute/connections?kind=network", headers=admin_headers)
    ).json()
    by_nic = {r["source_port"]: r for r in rows}

    vmnic0 = by_nic["vmnic0"]
    assert vmnic0["switch_port"]["allowed_vlans"] == "10,20,100"
    assert vmnic0["issues"] == ["VLAN 110 not allowed on the trunk (allowed: 10,20,100)"]

    vmnic1 = by_nic["vmnic1"]
    assert (vmnic1["target_name"], vmnic1["target_port"], vmnic1["via"]) == (
        "leaf-b",
        "Et11",
        ["mac-table"],
    )
    assert vmnic1["status"] == "matched"
    assert vmnic1["issues"] == []

    assert by_nic["vmnic2"]["issues"] == [
        "host tags VLAN 31 but the switch port is an access port (VLAN 31, untagged)"
    ]
    assert by_nic["vmnic3"]["status"] == "down"

    # The switch's port list: who is plugged in and what disagrees.
    ports = (
        await client.get(f"/api/v1/devices/{ids['leaf-a']}/switchports", headers=admin_headers)
    ).json()
    eth11 = next(p for p in ports if p["name"] == "Ethernet1/11")
    assert eth11["hosts"] == ["esx01.lab.local vmnic0"]
    assert eth11["host_vlans"] == ["10", "20", "110"]
    assert eth11["issues"] == vmnic0["issues"]
    eth49 = next(p for p in ports if p["name"] == "Ethernet1/49")
    assert (eth49["neighbor"], eth49["mac_count"], eth49["hosts"]) == ("spine Ethernet1/1", 1, [])

    # The diagram's cable carries the switch port configuration and the issues.
    dc = (await client.get("/api/v1/topology/datacenter", headers=admin_headers)).json()
    links = [lk for e in dc["edges"] for lk in e["links"]]
    lk = next(lk for lk in links if "vmnic0" in (lk["source_port"], lk["target_port"]))
    assert lk["switch_vlans"] == "trunk 10,20,100 (native 1)"
    assert lk["issues"] == vmnic0["issues"]
    lk = next(lk for lk in links if "vmnic1" in (lk["source_port"], lk["target_port"]))
    assert "found in the switch's MAC table" in lk["detail"]
    host = next(n for n in dc["nodes"] if n["kind"] == "host")
    port = next(p for p in host["ports"] if p["name"] == "vmnic2")
    assert (port["switch_vlans"], len(port["issues"])) == ("access 31", 1)

    # One alert per switch port, resolved once the port carries the VLAN.
    async with SessionLocal() as db:
        changes = await evaluate_alerts(db)
        await db.commit()
    vlan_alerts = sorted(a.title for a in changes.opened if a.category == "vlan")
    assert vlan_alerts == [
        "VLAN mismatch: esx01.lab.local vmnic0 on leaf-a Ethernet1/11",
        "VLAN mismatch: esx01.lab.local vmnic2 on leaf-b Ethernet32",
    ]
    async with SessionLocal() as db:
        port = await db.scalar(select(SwitchPort).where(SwitchPort.name == "Ethernet1/11"))
        port.allowed_vlans = "10,20,100-110"
        await db.commit()
        changes = await evaluate_alerts(db)
        await db.commit()
    assert [a.title for a in changes.resolved] == [vlan_alerts[0]]


async def test_mac_fallback_with_bonded_nics(client, admin_headers):
    """Bonded NICs share the bond's MAC: on a port-channel the switch learns it there (both
    NICs are on it); on a single port (active-backup) only one NIC can be."""
    sw = (
        await _device(
            client, admin_headers, hostname="leaf-x", management_ip="10.1.0.5", device_type="switch"
        )
    )["id"]
    manager = await _device(
        client,
        admin_headers,
        hostname="vme01",
        management_ip="10.1.5.6",
        device_type="hypervisor",
        api_platform="hpe_morpheus",
    )
    hosts = [
        HostInfo(
            name=name,
            nics=[
                HostNic(name="ens1f0", mac=mac, link_up=True, switch="bond0"),
                HostNic(name="ens1f1", mac=mac, link_up=True, switch="bond0"),
            ],
        )
        for name, mac in (("lacp01", "b4:7a:f1:00:31:01"), ("ab01", "b4:7a:f1:00:32:01"))
    ]
    async with SessionLocal() as db:
        await store_compute(db, await db.get(Device, manager["id"]), ComputeInventory(hosts=hosts))
        db.add_all(
            [
                MacEntry(device_id=sw, mac="b4:7a:f1:00:31:01", port="Po10", vlan=10),
                MacEntry(device_id=sw, mac="b4:7a:f1:00:32:01", port="Eth1/20", vlan=10),
            ]
        )
        await db.commit()
    rows = (
        await client.get("/api/v1/compute/connections?kind=network", headers=admin_headers)
    ).json()
    got = {(r["source"], r["source_port"]): (r["target_port"], r["status"]) for r in rows}
    assert got == {
        ("lacp01", "ens1f0"): ("Po10", "matched"),
        ("lacp01", "ens1f1"): ("Po10", "matched"),
        ("ab01", "ens1f0"): ("Eth1/20", "matched"),
        ("ab01", "ens1f1"): (None, "unmatched"),
    }
