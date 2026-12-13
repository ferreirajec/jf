"""Fibre Channel SAN switches: Brocade FOS and Cisco MDS parsers (old and new releases),
discovery over SSH, the SAN API, fabric redundancy, its alert and the storage readiness
check that uses it."""

import asyncio
from pathlib import Path

import pytest

from app.discovery import ssh as ssh_discovery
from app.discovery.ssh import _clean_output
from app.plugins.registry import get_ssh_plugin
from app.plugins.san import (
    _count,
    brocade_model,
    brocade_port_errors,
    brocade_ports,
    is_mds,
    mds_ports,
    vendor_from,
)
from app.san.service import _common_name, host_of
from app.storage.ontap import OntapDriver
from app.storage.readiness import INFO, OK, WARNING, check_readiness
from tests import sshsim
from tests.test_discovery import _credential, _device, _discover

DATA = Path(__file__).resolve().parent / "sshdata"
CRED = {
    "name": "ssh-san",
    "kind": "ssh",
    "username": sshsim.SSH_USER,
    "password": sshsim.SSH_PASSWORD,
}


def _outputs(folder: str, mds: bool) -> dict[str, str]:
    out = {}
    for f in (DATA / folder).glob("*.txt"):
        key = f.stem.replace("_", " ") if mds else f.stem
        out[key] = _clean_output(f.read_text())
    return out


# --- parsing (no network) ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("folder", "platform", "expected"),
    [
        (
            "brocade_fos",
            "brocade_fos",
            ("fabA-sw01", "G620", "BRCCZJ1931L00A", "v9.1.1b", 9, 5, 3, "FAB_A_CFG"),
        ),
        (
            "brocade_fos_v6",
            "brocade_fos",
            ("oldsan01", "300", "ALJ0634E07H", "v6.2.2f", 5, 2, 1, "OLD_CFG"),
        ),
        (
            "cisco_mds",
            "cisco_mds",
            ("fabB-mds01", "MDS 9148S", "JAF1934ABCD", "8.4(2c)", 8, 4, 2, "ZS_FAB_B"),
        ),
        (
            "cisco_mds_sanos",
            "cisco_mds",
            ("oldmds01", "MDS 9124", "JAE1105ABCD", "3.3(1c)", 3, 1, 1, "OLD_ZS"),
        ),
    ],
)
def test_parse_every_release(folder, platform, expected):
    result = get_ssh_plugin(platform).parse(_outputs(folder, platform == "cisco_mds"))
    san = result.san
    assert (
        result.sys_name,
        result.model,
        result.serial_number,
        result.firmware_version,
        len(san.ports),
        len(san.logins),
        len(san.zones),
        san.zoneset,
    ) == expected
    assert result.device_type == "san-switch"
    assert san.switch_wwn and san.fabrics
    assert all(lg.fabric for lg in san.logins)
    assert result.uptime_seconds or folder == "brocade_fos_v6"


def test_brocade_details():
    result = get_ssh_plugin("brocade_fos").parse(_outputs("brocade_fos", mds=False))
    san = result.san
    ports = {p.name: p for p in san.ports}
    assert (ports["0"].online, ports["0"].port_type, ports["0"].speed) == (True, "F", "16G")
    assert (ports["4"].state, ports["4"].link_failures, ports["4"].signal_losses) == (
        "No_Light",
        3,
        7,
    )
    assert ports["6"].port_type == "E" and ports["6"].neighbor == "fabA-sw02"
    assert ports["6"].crc_errors == 1200  # "1.2k"
    assert ports["7"].detail == "Disabled (Persistent)"
    logins = {lg.wwpn: lg for lg in san.logins}
    esx01 = logins["10:00:00:10:9b:11:22:01"]
    assert (esx01.port, esx01.kind, esx01.alias, esx01.vendor, esx01.fcid) == (
        "0",
        "initiator",
        "esx01_hba0",
        "Emulex",
        "0x0a0000",
    )
    assert logins["10:00:00:10:9b:33:44:01"].vendor == "QLogic"
    assert logins["50:0a:09:81:80:11:22:33"].kind == "target"
    assert san.fabrics[0].fabric_name == "FABRIC_A" and san.fabrics[0].principal
    assert [(n.local_port, n.remote_system_name, n.protocol) for n in result.neighbors] == [
        ("6", "fabA-sw02", "fc")
    ]
    assert {i.category for i in result.inventory} == {"power-supply", "fan", "chassis"}


def test_brocade_v6_without_device_type_or_port_index():
    san = get_ssh_plugin("brocade_fos").parse(_outputs("brocade_fos_v6", mds=False)).san
    kinds = {lg.alias: (lg.kind, lg.port) for lg in san.logins}
    # FC4s "FCP [inquiry]" marks a target; the port comes from the FCID area.
    assert kinds == {"host1_hba": ("initiator", "0"), "clariion_spa0": ("target", "3")}
    assert san.fabrics[0].fabric_wwn == "10:00:00:05:1e:0d:0e:0f"  # principal: oldsan02
    assert not san.fabrics[0].principal
    port0 = san.ports[0]
    assert (port0.crc_errors, port0.link_failures, port0.sync_losses, port0.signal_losses) == (
        5,
        2,
        4,
        1,
    )


def test_brocade_director_and_fos5_switchshow():
    director = """switchName:	core-x6
switchType:	165.0

Index Slot Port Address Media Speed        State    Proto
============================================================
   0    1    0   0a0000   id    N16     Online      FC  F-Port  10:00:00:10:9b:11:22:01
  16    1   16   0a1000   id    N32     Online      FC  E-Port  10:00:c4:f5:7c:aa:bb:09 "edge-01"
 256    4    0   0a0000   --    N32     No_Module   FC
"""
    ports = brocade_ports(director)
    assert [(p.name, p.index, p.port_type) for p in ports] == [
        ("1/0", 0, "F"),
        ("1/16", 16, "E"),
        ("4/0", 256, None),
    ]
    assert ports[1].neighbor == "edge-01"
    assert brocade_model("165.0") == "X6-4"
    assert brocade_model("999.1") == "switchType 999"
    fos5 = """switchName:	sw3800
port  0: id N2 Online         F-Port 10:00:00:00:c9:11:22:33
port  1: id N2 No_Light
port  2: id N2 Online         E-Port 10:00:00:60:69:aa:bb:cc "sw3800b" (downstream)
"""
    old = brocade_ports(fos5)
    assert [(p.name, p.online, p.port_type, p.speed) for p in old] == [
        ("0", True, "F", "2G"),
        ("1", False, None, "2G"),
        ("2", True, "E", "2G"),
    ]
    assert old[2].neighbor == "sw3800b"


def test_counters_and_helpers():
    assert [_count(v) for v in ("12", "1.2k", "665k", "7.0m", "1.2g", "x")] == [
        12,
        1200,
        665_000,
        7_000_000,
        1_200_000_000,
        None,
    ]
    errors = brocade_port_errors(
        "  frames  enc crc crc too\n  tx rx in err g_eof\n  3:  1k 2k 0 9 9 0 0 0 0 0 4 5 6 0 0\n"
    )
    assert errors["3"] == {
        "crc_errors": 9,
        "link_failures": 4,
        "sync_losses": 5,
        "signal_losses": 6,
    }
    assert vendor_from("QLE2742 FW:v9.08.02") == "QLogic"
    assert vendor_from("NetApp FAS8300 (ontap-01)") == "NetApp"
    assert vendor_from("something else") is None
    assert is_mds("cisco MDS 9396T 32G") and is_mds("Cisco Storage Area Networking (SAN-OS)")
    assert not is_mds("cisco Nexus9000 C93180YC-FX")
    assert _clean_output("% Invalid command at '^' marker.") == ""
    assert _clean_output("rbash: fcrfabricshow: command not found") == ""
    assert _clean_output("real output") == "real output"
    assert _common_name({"ontap01", "ontap02"}) == "ontap"
    assert _common_name({"array"}) == "array"


def test_mds_trunks_and_port_channels():
    ports = mds_ports(
        "fc1/5      1      E      on      trunking         swl    TE      16    1\n"
        "fc2/1      30     auto   on      up               lwl    F       32    --  edge\n"
        "fc2/2      1      auto   on      sfpAbsent        --     --      --    --\n"
    )
    assert [(p.name, p.online, p.port_type, p.speed, p.port_channel, p.vsan) for p in ports] == [
        ("fc1/5", True, "TE", "16G", "port-channel1", 1),
        ("fc2/1", True, "F", "32G", None, 30),
        ("fc2/2", False, None, None, None, 1),
    ]


@pytest.mark.parametrize(
    ("symbolic", "alias", "host"),
    [
        ("Emulex LPe32002 FV12 HN:esx01.example.net", None, "esx01"),
        (None, "esx02_hba1", "esx02"),
        (None, "db-01-fabA", "db-01"),
        (None, "SQL01_P0", "sql01"),
        (None, None, None),
    ],
)
def test_host_of(symbolic, alias, host):
    from app.models import SanLogin

    assert host_of(SanLogin(wwpn="x", symbolic=symbolic, alias=alias)) == host


# --- discovery and API against the simulator -----------------------------------------------


async def _san(client, admin_headers, ssh_sim, queued_runs) -> dict[str, int]:
    cid = await _credential(client, admin_headers, CRED)
    ids = {}
    for hostname, platform, given in (
        ("fabA-sw01", "brocade_fos", "brocade_fos"),
        ("fabB-mds01", "cisco_mds", "cisco_mds"),
    ):
        device = await _device(
            client,
            admin_headers,
            hostname=hostname,
            device_type="other",
            ssh_credential_id=cid,
            ssh_port=ssh_sim["ports"][platform],
            ssh_platform=given,
        )
        result = await _discover(client, admin_headers, device["id"], queued_runs)
        assert result["status"] == "success", result
        ids[hostname] = device["id"]
    return ids


async def test_discovery_and_san_api(client, admin_headers, ssh_sim, queued_runs):
    ids = await _san(client, admin_headers, ssh_sim, queued_runs)
    d = (await client.get(f"/api/v1/devices/{ids['fabA-sw01']}", headers=admin_headers)).json()
    assert (d["vendor"], d["model"], d["firmware_version"], d["device_type"]) == (
        "Brocade",
        "G620",
        "v9.1.1b",
        "san-switch",
    )
    mds = (await client.get(f"/api/v1/devices/{ids['fabB-mds01']}", headers=admin_headers)).json()
    assert (mds["model"], mds["device_type"]) == ("MDS 9148S", "san-switch")

    fabrics = (await client.get("/api/v1/san/fabrics", headers=admin_headers)).json()
    assert [(f["name"], f["initiators"], f["targets"], f["zoneset"]) for f in fabrics] == [
        ("fabB-mds01 VSAN 20", 2, 2, "ZS_FAB_B"),
        ("FABRIC_A", 3, 2, "FAB_A_CFG"),
    ]
    assert all(f["switches"][0]["principal"] for f in fabrics)

    switches = (await client.get("/api/v1/san/switches", headers=admin_headers)).json()
    brocade = next(s for s in switches if s["hostname"] == "fabA-sw01")
    assert (brocade["ports_total"], brocade["ports_online"], brocade["logins"]) == (9, 6, 5)
    assert brocade["ports_with_errors"] == 2 and brocade["fabrics"] == ["FABRIC_A"]

    detail = (
        await client.get(f"/api/v1/san/switches/{ids['fabB-mds01']}", headers=admin_headers)
    ).json()
    assert [p["name"] for p in detail["ports"]][:3] == ["fc1/1", "fc1/2", "fc1/3"]
    login = next(lg for lg in detail["logins"] if lg["alias"] == "esx02_hba1")
    assert (login["kind"], login["vendor"], login["zones"], login["fabric_name"]) == (
        "initiator",
        "QLogic",
        ["z_esx02_ontap"],
        "fabB-mds01 VSAN 20",
    )
    zone = next(z for z in detail["zones"] if z["name"] == "z_esx02_ontap")
    # device-alias members resolved to WWPNs through the name server
    assert "10:00:00:10:9b:33:44:02" in zone["members"]

    found = (await client.get("/api/v1/san/logins?q=esx01", headers=admin_headers)).json()
    assert sorted((lg["hostname"], lg["port"]) for lg in found) == [
        ("fabA-sw01", "0"),
        ("fabB-mds01", "fc1/1"),
    ]
    targets = (await client.get("/api/v1/san/logins?kind=target", headers=admin_headers)).json()
    assert len(targets) == 4
    zones = (
        await client.get("/api/v1/san/zones?q=10:00:00:10:9b:55:66:01", headers=admin_headers)
    ).json()
    assert [z["name"] for z in zones] == ["z_esx03_ontap"]

    report = (await client.get("/api/v1/san/redundancy", headers=admin_headers)).json()
    assert report["fabrics"] == 2 and report["ungrouped"] == []
    status = {(g["kind"], g["name"]): (g["status"], len(g["fabrics"])) for g in report["groups"]}
    assert status == {
        ("host", "esx01"): ("ok", 2),
        ("host", "esx02"): ("ok", 2),
        ("host", "esx03"): ("single-fabric", 1),
        ("storage", "ontap"): ("ok", 2),
    }
    assert report["groups"][0]["name"] == "esx03"  # problems first

    neighbors = (
        await client.get(f"/api/v1/devices/{ids['fabA-sw01']}/neighbors", headers=admin_headers)
    ).json()
    assert [(n["protocol"], n["remote_system_name"]) for n in neighbors] == [("fc", "fabA-sw02")]

    # Alerts: the host in one fabric only
    r = await client.post("/api/v1/alerts/evaluate", headers=admin_headers)
    assert r.status_code == 200, r.text
    alerts = (await client.get("/api/v1/alerts?category=san", headers=admin_headers)).json()
    assert [a["title"] for a in alerts["items"]] == ["Host esx03 reaches only fabric FABRIC_A"]

    # A switch deleted takes its SAN data with it
    r = await client.delete(f"/api/v1/devices/{ids['fabB-mds01']}", headers=admin_headers)
    assert r.status_code == 204
    fabrics = (await client.get("/api/v1/san/fabrics", headers=admin_headers)).json()
    assert [f["name"] for f in fabrics] == ["FABRIC_A"]
    r = await client.get(f"/api/v1/san/switches/{ids['fabB-mds01']}", headers=admin_headers)
    assert r.status_code == 404


async def test_autodetect_brocade_and_san_os(ssh_sim, monkeypatch):
    auth = ssh_discovery.SshAuth(sshsim.SSH_USER, sshsim.SSH_PASSWORD)
    platform, outputs = await asyncio.to_thread(
        ssh_discovery.collect, "127.0.0.1", ssh_sim["ports"]["brocade_fos"], auth, None, 10
    )
    assert platform == "brocade_fos" and "fabA-sw01" in outputs["switchshow"]

    # Old SAN-OS switches are not known to SSHDetect: the version tells.
    class NoDetect:
        def __init__(self, **_):
            self.connection = type("C", (), {"disconnect": lambda self: None})()

        def autodetect(self):
            return None

    monkeypatch.setattr(ssh_discovery, "SSHDetect", NoDetect)
    platform, outputs = await asyncio.to_thread(
        ssh_discovery.collect, "127.0.0.1", ssh_sim["ports"]["cisco_mds"], auth, None, 10
    )
    assert platform == "cisco_mds"
    assert "fc1/1" in outputs["show flogi database"]


# --- storage readiness: fabrics ------------------------------------------------------------


def _fc_san(state):
    """An FC igroup for two ESXi hosts mapped to a LUN, and one FC LIF per node."""
    lun = state.add_lun("/vol/sql_data/lun1", "svm_san", 100 * 1024**3, "vmware")
    group = state.add_igroup(
        "esx", "svm_san", "vmware", ["10:00:00:10:9b:11:22:01", "10:00:00:10:9b:55:66:01"]
    )
    group["protocol"] = "fcp"
    state.maps.append({"lun": lun, "igroup": group})
    state.fc_lifs = [
        {
            "name": f"fc_n{n}",
            "svm": {"name": "svm_san"},
            "wwpn": f"50:0a:09:8{n}:80:11:22:33",
            "location": {"home_node": {"name": f"ontap-lab-0{n}"}},
            "state": "up",
        }
        for n in (1, 2)
    ]


async def _report(sim, fabrics):
    async with OntapDriver("127.0.0.1", sim.port, "admin", "netapp123!", False) as driver:
        return await check_readiness(driver, fabrics)


def _fabric_checks(report):
    return [(c.status, c.detail) for c in report.checks if c.area == "SAN fabrics"]


async def test_readiness_fabrics(ontap_sim):
    _fc_san(ontap_sim.state)
    assert _fabric_checks(await _report(ontap_sim, None)) == []
    unknown = _fabric_checks(await _report(ontap_sim, {}))
    assert unknown[0][0] == INFO and "no FC switch discovered" in unknown[0][1]

    fabrics = {
        "10:00:00:10:9b:11:22:01": {"A"},
        "10:00:00:10:9b:55:66:01": {"A"},
        "50:0a:09:81:80:11:22:33": {"A", "B"},
        "50:0a:09:82:80:11:22:33": {"A"},
    }
    checks = _fabric_checks(await _report(ontap_sim, fabrics))
    assert (WARNING, "the FC ports of node ontap-lab-02 reach only fabric A") in checks
    assert any(
        s == WARNING and "svm_san/esx: its initiators reach only fabric A" in d for s, d in checks
    )

    fabrics["10:00:00:10:9b:55:66:01"] = {"B"}
    fabrics["50:0a:09:82:80:11:22:33"] = {"A", "B"}
    checks = _fabric_checks(await _report(ontap_sim, fabrics))
    assert checks == [(OK, "1 igroup in two fabrics: svm_san/esx (A, B)")]
