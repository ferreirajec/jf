from pathlib import Path

import pytest

from app.plugins.registry import get_ssh_plugin
from app.plugins.ssh_cli import classify, uptime_seconds
from tests import sshsim
from tests.test_discovery import _credential, _device, _discover

DATA = Path(__file__).resolve().parent / "sshdata"
SSH_PASSWORD_CRED = {
    "name": "ssh-netops",
    "kind": "ssh",
    "username": sshsim.SSH_USER,
    "password": sshsim.SSH_PASSWORD,
    "enable_secret": sshsim.ENABLE_SECRET,
}


def _outputs(platform: str) -> dict[str, str]:
    plugin = get_ssh_plugin(platform)
    return {
        c: (DATA / platform / f"{c.replace(' ', '_')}.txt").read_text() for c in plugin.commands
    }


# --- parsing (no network) ---------------------------------------------------------------


def test_uptime_and_classify():
    assert uptime_seconds("12 weeks, 3 days, 4 hours, 25 minutes") == 7_532_700
    assert uptime_seconds("41 day(s), 6 hour(s), 2 minute(s), 9 second(s)") == 3_564_129
    assert uptime_seconds("3 weeks, 2 days, 5 hours and 12 minutes") == 2_005_920
    assert uptime_seconds("") is None
    assert classify("Switch 1 - Power Supply A", None, "PWR-C1-715WAC") == "power-supply"
    assert classify("Fan 1", "Chassis Fan Module", "NXA-FAN-30CFM-B") == "fan"
    assert classify("TenGigabitEthernet1/1/1", "SFP-10GBase-SR", "SFP-10G-SR") == "transceiver"
    assert classify("Chassis", "Nexus9000 C93180YC-FX Chassis", "N9K-C93180YC-FX") == "chassis"
    assert classify("Slot 1", "48x10/25G Ethernet Module", "N9K-C93180YC-FX") == "module"


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        (
            "cisco_ios",
            ("lab-sw-02", "Cisco", "C9300-48P", "FOC2501X1YZ", "17.9.4a", 7_532_700),
        ),
        (
            "cisco_nxos",
            ("lab-nx-01", "Cisco", "N9K-C93180YC-FX", "FDO23040ABC", "9.3(12)", 3_564_129),
        ),
        (
            "arista_eos",
            (
                "lab-leaf-02.example.net",
                "Arista",
                "DCS-7050SX3-48YC8",
                "JPE21330622",
                "4.31.2F",
                2_005_920,
            ),
        ),
    ],
)
def test_parse_recorded_output(platform, expected):
    r = get_ssh_plugin(platform).parse(_outputs(platform))
    assert (
        r.sys_name,
        r.vendor,
        r.model,
        r.serial_number,
        r.firmware_version,
        r.uptime_seconds,
    ) == expected
    assert r.health is None  # SSH plugins do not read sensors
    categories = [i.category for i in r.inventory]
    assert "chassis" in categories and "power-supply" in categories
    transceivers = [i for i in r.inventory if i.category == "transceiver"]
    assert transceivers and all(t.port for t in transceivers)
    assert r.neighbors[0].remote_system_name == "core-sw-01"
    assert r.neighbors[0].remote_management_ip == "10.0.0.2"


def test_parse_cisco_ios_details():
    r = get_ssh_plugin("cisco_ios").parse(_outputs("cisco_ios"))
    assert [(i.category, i.name) for i in r.inventory[:2]] == [
        ("stack", "c93xx Stack"),
        ("chassis", "Switch 1"),
    ]
    n = r.neighbors[0]
    assert (n.local_port, n.remote_port, n.remote_port_description) == (
        "Te1/1/1",
        "Ethernet50/1",
        "to lab-sw-02",
    )


def test_parse_empty_output():
    r = get_ssh_plugin("cisco_ios").parse({})
    assert (r.firmware_version, r.inventory, r.neighbors) == (None, [], [])


def test_cisco_xe_uses_ios_plugin():
    assert get_ssh_plugin("cisco_xe").metadata.name == "ssh_cisco_ios"


# --- credentials and device settings ----------------------------------------------------


async def test_ssh_credential_api(client, admin_headers, ssh_sim):
    r = await client.post("/api/v1/credentials", headers=admin_headers, json=SSH_PASSWORD_CRED)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "ssh" and body["username"] == sshsim.SSH_USER
    assert body["secret_fields"] == ["enable_secret", "password"]
    assert "password" not in body and sshsim.SSH_PASSWORD not in r.text

    # Swap the password for a key, and drop the enable secret.
    r = await client.patch(
        f"/api/v1/credentials/{body['id']}",
        headers=admin_headers,
        json={"password": None, "enable_secret": None, "private_key": ssh_sim["private_key"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["secret_fields"] == ["private_key"]

    # Removing the only way to log in is refused.
    r = await client.patch(
        f"/api/v1/credentials/{body['id']}", headers=admin_headers, json={"private_key": None}
    )
    assert r.status_code == 422


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"username": "u"}, "password or a private key"),
        ({"password": "x"}, "username is required"),
        ({"username": "u", "private_key": "not a key"}, "private key could not be read"),
    ],
)
async def test_ssh_credential_validation(client, admin_headers, body, message):
    r = await client.post(
        "/api/v1/credentials", headers=admin_headers, json={"name": "bad", "kind": "ssh", **body}
    )
    assert r.status_code == 422
    assert message in r.text


async def test_device_credential_kinds_and_platform(client, admin_headers):
    ssh_id = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    snmp_id = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": "public"}
    )
    for extra, message in [
        ({"credential_id": ssh_id}, "credential_id must be an SNMP credential"),
        ({"ssh_credential_id": snmp_id}, "ssh_credential_id must be an SSH credential"),
        ({"ssh_platform": "junos_magic"}, "Unsupported SSH platform"),
    ]:
        r = await client.post(
            "/api/v1/devices",
            headers=admin_headers,
            json={
                "hostname": "x",
                "management_ip": "10.0.0.1",
                "vendor": "v",
                "device_type": "switch",
                **extra,
            },
        )
        assert r.status_code == 422 and message in r.text, r.text

    device = await _device(
        client, admin_headers, ssh_credential_id=ssh_id, ssh_platform="cisco_ios"
    )
    assert (device["ssh_port"], device["ssh_platform"]) == (22, "cisco_ios")
    # A credential used only for SSH still counts as in use.
    cred = (await client.get(f"/api/v1/credentials/{ssh_id}", headers=admin_headers)).json()
    assert cred["device_count"] == 1
    r = await client.delete(f"/api/v1/credentials/{ssh_id}", headers=admin_headers)
    assert r.status_code == 409

    platforms = (await client.get("/api/v1/devices/ssh-platforms", headers=admin_headers)).json()
    assert {"cisco_ios", "cisco_xe", "cisco_nxos", "arista_eos"} <= set(platforms)
    plugins = (await client.get("/api/v1/plugins", headers=admin_headers)).json()
    ssh = {p["name"]: p for p in plugins if p["protocol"] == "ssh"}
    assert ssh["ssh_arista_eos"]["platforms"] == ["arista_eos"]


# --- discovery against the simulator ----------------------------------------------------


async def test_ssh_discovery_with_password_and_enable(client, admin_headers, ssh_sim, queued_runs):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="lab-sw-02",
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_ios"],
        ssh_platform="cisco_ios",
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result == {"status": "success", "error": None, "plugin": "ssh_cisco_ios"}

    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert (d["status"], d["vendor"], d["model"], d["firmware_version"], d["serial_number"]) == (
        "online",
        "Cisco",
        "C9300-48P",
        "17.9.4a",
        "FOC2501X1YZ",
    )
    assert d["health_status"] == "unknown"  # no sensors over SSH
    inventory = (
        await client.get(f"/api/v1/devices/{device['id']}/inventory", headers=admin_headers)
    ).json()
    assert len(inventory) == 7
    neighbors = (
        await client.get(f"/api/v1/devices/{device['id']}/neighbors", headers=admin_headers)
    ).json()
    assert [(n["protocol"], n["remote_system_name"]) for n in neighbors] == [
        ("cdp", "access-sw-07.example.net"),
        ("lldp", "core-sw-01"),
        ("lldp", "core-sw-02"),
    ]
    history = (
        await client.get(f"/api/v1/devices/{device['id']}/firmware", headers=admin_headers)
    ).json()
    assert history["history"][0]["new_version"] == "17.9.4a"


async def test_ssh_discovery_with_private_key(client, admin_headers, ssh_sim, queued_runs):
    cid = await _credential(
        client,
        admin_headers,
        {
            "name": "ssh-key",
            "kind": "ssh",
            "username": sshsim.SSH_USER,
            "private_key": ssh_sim["private_key"],
        },
    )
    device = await _device(
        client,
        admin_headers,
        hostname="leaf2",
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["arista_eos"],
        ssh_platform="arista_eos",
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "success", result
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert (d["sys_name"], d["firmware_version"]) == ("lab-leaf-02.example.net", "4.31.2F")


async def test_ssh_platform_autodetect(client, admin_headers, ssh_sim, queued_runs):
    cid = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="nx1",
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_nxos"],
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result == {"status": "success", "error": None, "plugin": "ssh_cisco_nxos"}


async def test_ssh_wrong_password(client, admin_headers, ssh_sim, queued_runs):
    cid = await _credential(
        client,
        admin_headers,
        {"name": "bad", "kind": "ssh", "username": sshsim.SSH_USER, "password": "wrong"},
    )
    device = await _device(
        client,
        admin_headers,
        ssh_credential_id=cid,
        ssh_port=ssh_sim["ports"]["cisco_nxos"],
        ssh_platform="cisco_nxos",
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "failed"
    assert result["error"].startswith("SSH: ") and "Authentication" in result["error"]
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert d["status"] == "unreachable"


async def test_snmp_and_ssh_combined(client, admin_headers, snmp_agent, ssh_sim, queued_runs):
    snmp_id = await _credential(
        client, admin_headers, {"name": "v2c", "kind": "snmp-v2c", "community": "cisco-switch"}
    )
    ssh_id = await _credential(client, admin_headers, SSH_PASSWORD_CRED)
    device = await _device(
        client,
        admin_headers,
        credential_id=snmp_id,
        snmp_port=snmp_agent,
        ssh_credential_id=ssh_id,
        ssh_port=ssh_sim["ports"]["cisco_ios"],
        ssh_platform="cisco_ios",
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result == {"status": "success", "error": None, "plugin": "cisco+ssh_cisco_ios"}
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert d["firmware_version"] == "15.2(4)E10"  # SNMP comes first
    assert d["health_status"] == "warning"  # health comes from SNMP

    # SNMP down, SSH up: still a success, with the SNMP error kept on the run.
    await client.patch(
        f"/api/v1/devices/{device['id']}", headers=admin_headers, json={"snmp_port": 9}
    )
    result = await _discover(client, admin_headers, device["id"], queued_runs)
    assert result["status"] == "success" and result["plugin"] == "ssh_cisco_ios"
    assert result["error"].startswith("SNMP: ")
    d = (await client.get(f"/api/v1/devices/{device['id']}", headers=admin_headers)).json()
    assert d["status"] == "online"
    assert d["firmware_version"] == "17.9.4a"
    assert d["last_discovery_error"].startswith("SNMP: ")
    assert d["health_status"] == "warning"  # previous readings stay until SNMP answers again
