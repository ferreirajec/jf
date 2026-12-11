import pytest

from app.db.session import SessionLocal
from app.models import Device, DeviceNeighbor, DeviceType
from app.netnames import normalize_port, short_name
from app.plugins.base import NeighborInfo, merge_neighbors
from tests.conftest import login
from tests.test_discovery import _credential, _device, _discover


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("Te1/1/1", "tengige1/1/1"),
        ("TenGigabitEthernet1/1/1", "tengige1/1/1"),
        ("Eth1/49", "ethernet1/49"),
        ("Ethernet1/49", "ethernet1/49"),
        ("Gi1/0/1", "gige1/0/1"),
        ("GigabitEthernet1/0/1", "gige1/0/1"),
        ("Hu1/0/49", "hundredgige1/0/49"),
        ("Po10", "port-channel10"),
        ("00:1c:73:00:bb:31", "00:1c:73:00:bb:31"),
        (None, None),
    ],
)
def test_normalize_port(raw, normalized):
    assert normalize_port(raw) == normalized


def test_short_name():
    assert short_name("core-sw-01.example.net") == "core-sw-01"
    assert short_name("lab-nx-01(FDO23040ABC)") == "lab-nx-01"
    assert short_name("CORE-SW-01") == "core-sw-01"
    assert short_name("10.0.0.2") == "10.0.0.2"
    assert short_name("") is None


def test_merge_lldp_and_cdp():
    lldp = [NeighborInfo("Te1/1/1", "core-sw-01.example.net", "Ethernet1")]
    cdp = [
        NeighborInfo(
            "TenGigabitEthernet1/1/1",
            "core-sw-01",
            "Ethernet1",
            remote_platform="N9K",
            protocol="cdp",
        ),
        NeighborInfo("Gi1/0/1", "access-sw", "Gi0/1", protocol="cdp"),
    ]
    merged = merge_neighbors(lldp, cdp)
    assert [(n.protocol, n.local_port) for n in merged] == [("lldp", "Te1/1/1"), ("cdp", "Gi1/0/1")]
    assert merged[0].remote_platform == "N9K"  # borrowed from the CDP twin


async def _seed() -> dict[str, int]:
    """sw1 and sw2 in LIS, sw3 in POR, lonely in LIS, plus neighbour rows."""
    async with SessionLocal() as db:
        devices = {
            name: Device(
                hostname=name,
                management_ip=ip,
                vendor="Cisco",
                device_type=DeviceType.SWITCH,
                site=site,
                sys_name=sys_name,
            )
            for name, ip, site, sys_name in [
                ("sw1", "10.1.0.1", "LIS", "sw1.example.net"),
                ("sw2", "10.1.0.2", "LIS", None),
                ("sw3", "10.2.0.3", "POR", None),
                ("lonely", "10.1.0.9", "LIS", None),
            ]
        }
        db.add_all(devices.values())
        await db.flush()
        ids = {name: d.id for name, d in devices.items()}

        def nb(dev, local, name, remote, protocol="lldp", ip=None, platform=None):
            return DeviceNeighbor(
                device_id=ids[dev],
                local_port=local,
                remote_system_name=name,
                remote_port=remote,
                remote_management_ip=ip,
                remote_platform=platform,
                protocol=protocol,
            )

        db.add_all(
            [
                # One cable seen from both ends, with different protocols and names.
                nb("sw1", "Te1/1/1", "sw2.example.net", "Te1/1/1"),
                nb("sw2", "TenGigabitEthernet1/1/1", "sw1", "TenGigabitEthernet1/1/1", "cdp"),
                # A second, parallel cable that only sw1 reports.
                nb("sw1", "Te1/1/2", "sw2", "Te1/1/2"),
                # Both sw1 and sw3 see the same unmanaged access point.
                nb("sw1", "Gi1/0/5", "ap-01.example.net", "eth0", "cdp", "10.9.9.9", "AIR-AP"),
                nb("sw3", "Gi1/0/7", "AP-01", "eth1"),
                # sw3 is linked to sw2 and known only by its IP on sw2.
                nb("sw2", "Te1/1/4", None, "Te1/0/1", ip="10.2.0.3"),
                # No name, no IP, no chassis: cannot be placed.
                nb("sw3", "Gi1/0/8", None, None),
            ]
        )
        await db.commit()
        return ids


async def test_topology_graph(client, admin_headers):
    ids = await _seed()
    topo = (await client.get("/api/v1/topology", headers=admin_headers)).json()
    nodes = {n["id"]: n for n in topo["nodes"]}
    k = {name: f"device:{i}" for name, i in ids.items()}
    assert set(nodes) == {*k.values(), "external:ap-01"}
    assert nodes[k["lonely"]]["kind"] == "device"  # isolated devices are still shown
    ap = nodes["external:ap-01"]
    assert (ap["kind"], ap["label"], ap["management_ip"], ap["platform"]) == (
        "external",
        "ap-01.example.net",
        "10.9.9.9",
        "AIR-AP",
    )
    assert nodes[k["sw1"]]["site"] == "LIS" and nodes[k["sw1"]]["status"] == "unknown"
    assert topo["sites"] == ["LIS", "POR"]

    edges = {frozenset((e["source"], e["target"])): e for e in topo["edges"]}
    assert len(edges) == 4
    sw1_sw2 = edges[frozenset((k["sw1"], k["sw2"]))]
    flip = sw1_sw2["source"] != k["sw1"]  # report ports from sw1's side
    links = sorted(
        (
            (
                link["target_port"] if flip else link["source_port"],
                link["source_port"] if flip else link["target_port"],
                link["protocols"],
                link["confirmed"],
            )
            for link in sw1_sw2["links"]
        ),
        key=str,
    )
    assert links == [
        ("Te1/1/1", "TenGigabitEthernet1/1/1", ["cdp", "lldp"], True),
        ("Te1/1/2", "Te1/1/2", ["lldp"], False),
    ]
    assert len(sw1_sw2["links"]) == 2
    assert frozenset((k["sw2"], k["sw3"])) in edges  # matched by management IP
    assert frozenset((k["sw1"], "external:ap-01")) in edges
    assert frozenset((k["sw3"], "external:ap-01")) in edges


async def test_topology_filters(client, admin_headers):
    ids = await _seed()
    topo = (
        await client.get("/api/v1/topology", params={"site": "LIS"}, headers=admin_headers)
    ).json()
    labels = {n["label"] for n in topo["nodes"]}
    # LIS devices, their external neighbour, and sw3 because sw2 links to it.
    assert labels == {"sw1", "sw2", "lonely", "sw3", "ap-01.example.net"}
    assert not any(
        {e["source"], e["target"]} == {f"device:{ids['sw3']}", "external:ap-01"}
        for e in topo["edges"]
    )

    topo = (
        await client.get("/api/v1/topology", params={"external": "false"}, headers=admin_headers)
    ).json()
    assert all(n["kind"] == "device" for n in topo["nodes"])
    assert len(topo["edges"]) == 2


async def test_topology_positions(client, admin_headers):
    ids = await _seed()
    key = f"device:{ids['sw1']}"
    body = {
        "positions": [{"key": key, "x": 120.5, "y": -40}, {"key": "external:ap-01", "x": 1, "y": 2}]
    }
    assert (
        await client.put("/api/v1/topology/positions", json=body, headers=admin_headers)
    ).status_code == 204
    # Saving again updates in place.
    body["positions"][0]["x"] = 300
    await client.put("/api/v1/topology/positions", json=body, headers=admin_headers)
    nodes = {
        n["id"]: n
        for n in (await client.get("/api/v1/topology", headers=admin_headers)).json()["nodes"]
    }
    assert (nodes[key]["x"], nodes[key]["y"]) == (300, -40)
    assert nodes[f"device:{ids['sw2']}"]["x"] is None

    # Viewers can look but not rearrange.
    await client.post(
        "/api/v1/auth/users",
        headers=admin_headers,
        json={"username": "viewer", "password": "viewer-pass-123", "role": "viewer"},
    )
    viewer = await login(client, "viewer", "viewer-pass-123")
    assert (await client.get("/api/v1/topology", headers=viewer)).status_code == 200
    assert (
        await client.put("/api/v1/topology/positions", json=body, headers=viewer)
    ).status_code == 403

    assert (
        await client.delete("/api/v1/topology/positions", headers=admin_headers)
    ).status_code == 204
    nodes = (await client.get("/api/v1/topology", headers=admin_headers)).json()["nodes"]
    assert all(n["x"] is None for n in nodes)


async def test_topology_from_discovery(client, admin_headers, snmp_agent, queued_runs):
    """Discover the simulated Cisco and Arista switches: both uplink to core-sw-01."""
    core = await _device(client, admin_headers, hostname="core-sw-01", management_ip="10.0.0.2")
    for community, hostname in (("cisco-switch", "lab-sw-01"), ("arista-leaf", "lab-leaf-01")):
        cid = await _credential(
            client, admin_headers, {"name": community, "kind": "snmp-v2c", "community": community}
        )
        d = await _device(
            client, admin_headers, hostname=hostname, credential_id=cid, snmp_port=snmp_agent
        )
        assert (await _discover(client, admin_headers, d["id"], queued_runs))["status"] == "success"

    topo = (await client.get("/api/v1/topology", headers=admin_headers)).json()
    nodes = {n["id"]: n for n in topo["nodes"]}
    core_key = f"device:{core['id']}"
    core_edges = [e for e in topo["edges"] if core_key in (e["source"], e["target"])]
    assert len(core_edges) == 2  # lab-sw-01 and lab-leaf-01
    externals = sorted(n["label"] for n in nodes.values() if n["kind"] == "external")
    # core-sw-02 is seen by both switches but is one node; CDP neighbours are included.
    assert externals == ["access-sw-07.example.net", "core-sw-02", "lab-nx-01"]
    assert len(topo["edges"]) == 6
