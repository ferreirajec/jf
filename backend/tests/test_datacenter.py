"""The data center diagram: network, compute (hosts by cluster, SimpliVity nodes), SAN and
storage on one map, and the links between the layers."""

from app.compute.base import (
    ComputeInventory,
    DatastoreInfo,
    HostHba,
    HostInfo,
    HostNic,
    NicPeer,
    VmkernelInfo,
)
from app.compute.hci import HciCluster, HciHost, HciInventory
from app.compute.service import store_compute, store_hci
from app.db.session import SessionLocal
from app.models import Device, DeviceNeighbor, SanLogin, SanSwitch
from tests.test_discovery import _device
from tests.test_storage import _array

FABRIC = "10:00:00:27:f8:aa:bb:cc"


async def _scenario(client, headers, ontap_sim) -> dict:
    # The array's FC LIF behind the target login on mds-a: recognised by its WWPN.
    ontap_sim.state.fc_lifs = [
        {
            "name": "fc_n1_0e",
            "svm": {"name": "svm_san"},
            "wwpn": "20:01:00:a0:98:00:00:01",
            "state": "up",
            "location": {"home_node": {"name": "ontap-01"}, "home_port": {"name": "0e"}},
        }
    ]
    ids = {"array": await _array(client, headers, ontap_sim)}
    for name, ip, kind in (
        ("spine-01", "10.0.0.1", "switch"),
        ("leaf-01", "10.0.0.11", "switch"),
        ("leaf-02", "10.0.0.12", "switch"),
        ("mds-a", "10.0.0.21", "san-switch"),
        ("rack1-u12", "10.9.0.12", "server"),
        ("rack2-u01", "10.9.0.21", "server"),
    ):
        ids[name] = (
            await _device(
                client,
                headers,
                hostname=name,
                management_ip=ip,
                device_type=kind,
                **({"serial_number": "CZJ0010R0X"} if name == "rack1-u12" else {}),
            )
        )["id"]
    manager = await _device(
        client,
        headers,
        hostname="hvm-mgr",
        management_ip="10.10.0.5",
        vendor="HPE",
        device_type="hypervisor",
        api_platform="hpe_morpheus",
    )
    federation = await _device(
        client,
        headers,
        hostname="svt-ovc",
        management_ip="10.20.0.31",
        vendor="HPE",
        device_type="hypervisor",
        api_platform="hpe_simplivity",
    )
    ids["manager"], ids["federation"] = manager["id"], federation["id"]

    inventory = ComputeInventory(
        hosts=[
            HostInfo(
                name="hvm01.lab.local",
                cluster="hvm-prod",
                serial_number="CZJ0010R0X",
                management_ip="10.20.0.21",
                cpu_cores=64,
                memory_bytes=512 * 1024**3,
                vm_count=3,
                connection_state="connected",
                power_state="on",
                nics=[
                    HostNic(
                        name="ens1f0",
                        mac="b4:7a:f1:00:21:01",
                        link_up=True,
                        peer=NicPeer(protocol="lldp", system="leaf-01", port="Ethernet1/5"),
                        portgroups=["Management", "VM-120"],
                        vlans=["10", "120"],
                        roles=["management", "vm"],
                    ),
                    HostNic(
                        name="ens1f1",
                        mac="b4:7a:f1:00:21:02",
                        link_up=True,
                        peer=NicPeer(protocol="lldp", system="leaf-02", port="Ethernet1/5"),
                    ),
                ],
                hbas=[HostHba(name="fc0", kind="fc", wwpn="21:00:f4:e9:d4:a1:b2:c3")],
            ),
            HostInfo(
                name="hvm02.lab.local",
                cluster="hvm-prod",
                management_ip="10.20.0.22",
                vm_count=2,
                connection_state="connected",
                power_state="on",
                nics=[
                    HostNic(
                        name="vmnic4",
                        mac="b4:7a:f1:00:22:04",
                        link_up=True,
                        peer=NicPeer(protocol="cdp", system="leaf-02", port="Ethernet1/7"),
                        portgroups=["iSCSI-A"],
                        vlans=["30"],
                        roles=["iscsi"],
                    ),
                    HostNic(name="vmnic5", mac="b4:7a:f1:00:22:05", link_up=False),
                ],
                hbas=[
                    HostHba(
                        name="vmhba64",
                        kind="iscsi",
                        iqn="iqn.1998-01.com.vmware:hvm02",
                        targets=["10.0.2.11:3260", "10.9.9.9:3260"],
                        bound_nics=["vmk2"],
                    )
                ],
                vmkernels=[
                    VmkernelInfo(
                        name="vmk2",
                        ip="10.0.2.102",
                        portgroup="iSCSI-A",
                        vlan="30",
                        services=["iscsi"],
                        uplinks=["vmnic4"],
                    )
                ],
            ),
        ],
        datastores=[
            DatastoreInfo(
                name="nfs_ds01",
                kind="NFS",
                remote_host="10.0.0.50",
                remote_path="/vm_ds01/",
                hosts=["hvm01.lab.local", "hvm02.lab.local"],
            ),
        ],
    )
    hci_inventory = HciInventory(
        clusters=[
            HciCluster(
                name="SVT-Lisboa",
                version="4.2.1",
                members=["hvm01.lab.local", "hvm02.lab.local"],
                arbiter_address="10.20.0.50",
                arbiter_connected=False,
            ),
            HciCluster(name="SVT-Edge", version="4.2.1", members=["svt-edge01.lab.local"]),
        ],
        hosts=[
            HciHost(name="hvm01.lab.local", cluster="SVT-Lisboa", version="4.2.1", state="ALIVE"),
            HciHost(
                name="hvm02",
                cluster="SVT-Lisboa",
                version="4.2.1",
                state="ALIVE",
                management_ip="10.20.0.22",
            ),
            # No manager reports it: a node of its own.
            HciHost(
                name="svt-edge01.lab.local", cluster="SVT-Edge", version="4.2.1", state="FAULTY"
            ),
        ],
    )
    async with SessionLocal() as db:
        await store_compute(db, await db.get(Device, ids["manager"]), inventory)
        await store_hci(db, await db.get(Device, ids["federation"]), hci_inventory)
        db.add_all(
            [
                # leaf <-> spine, seen from both ends
                DeviceNeighbor(
                    device_id=ids["leaf-01"],
                    local_port="Ethernet1/49",
                    remote_system_name="spine-01",
                    remote_port="Ethernet1/1",
                    protocol="lldp",
                ),
                DeviceNeighbor(
                    device_id=ids["spine-01"],
                    local_port="Ethernet1/1",
                    remote_system_name="leaf-01",
                    remote_port="Ethernet1/49",
                    protocol="lldp",
                ),
                # leaf-02 sees the host by name: the host, not an unmanaged neighbour
                DeviceNeighbor(
                    device_id=ids["leaf-02"],
                    local_port="Ethernet1/5",
                    remote_system_name="hvm01",
                    remote_port="ens1f1",
                    protocol="lldp",
                ),
                # and an unmanaged firewall
                DeviceNeighbor(
                    device_id=ids["spine-01"],
                    local_port="Ethernet1/48",
                    remote_system_name="fw-edge",
                    remote_port="port1",
                    protocol="lldp",
                ),
                # the other end of an ISL, not in the inventory: in the SAN band
                DeviceNeighbor(
                    device_id=ids["mds-a"],
                    local_port="fc1/48",
                    remote_system_name="mds-a2",
                    remote_port="fc1/48",
                    protocol="fc",
                ),
                SanSwitch(
                    device_id=ids["mds-a"],
                    switch_wwn="20:00:00:27:f8:aa:bb:cc",
                    fabrics=[{"vsan": 10, "fabric_wwn": FABRIC, "principal": True}],
                ),
                SanLogin(
                    device_id=ids["mds-a"],
                    port="fc1/3",
                    wwpn="21:00:f4:e9:d4:a1:b2:c3",
                    vsan=10,
                    fabric=FABRIC,
                    kind="initiator",
                ),
                SanLogin(
                    device_id=ids["mds-a"],
                    port="fc1/9",
                    wwpn="20:01:00:a0:98:00:00:01",
                    vsan=10,
                    fabric=FABRIC,
                    kind="target",
                    alias="ontap-lab_0a",
                ),
            ]
        )
        await db.commit()
    return ids


async def test_datacenter_diagram(client, admin_headers, ontap_sim):
    ids = await _scenario(client, admin_headers, ontap_sim)
    r = await client.get("/api/v1/topology/datacenter", headers=admin_headers)
    assert r.status_code == 200
    dc = r.json()
    nodes = {n["label"]: n for n in dc["nodes"]}
    layer = {k: v["layer"] for k, v in nodes.items()}
    assert layer == {
        "spine-01": "network",
        "leaf-01": "network",
        "leaf-02": "network",
        "fw-edge": "network",
        "hvm01.lab.local": "compute",
        "hvm02.lab.local": "compute",
        "svt-edge01.lab.local": "compute",
        "rack2-u01": "compute",  # a server that is no hypervisor host
        "mds-a": "san",
        "mds-a2": "san",
        "ontap-lab": "storage",
    }
    # Not on the map: the managers, the federation, and the server that is a host.
    assert "hvm-mgr" not in nodes and "rack1-u12" not in nodes and "svt-ovc" not in nodes
    assert nodes["fw-edge"]["kind"] == "external"

    hvm01 = nodes["hvm01.lab.local"]
    assert hvm01["kind"] == "host" and hvm01["device_id"] == ids["rack1-u12"]
    assert "3 VM(s) · 64 cores · 512 GB" in hvm01["lines"]
    assert any(x.startswith("SimpliVity SVT-Lisboa · OmniStack 4.2.1") for x in hvm01["lines"])
    # The node is fine; the Arbiter of its SimpliVity cluster is down (on the group below).
    assert hvm01["status"] == "ok"
    edge01 = nodes["svt-edge01.lab.local"]
    assert (edge01["kind"], edge01["status"]) == ("hci-node", "error")

    groups = {g["id"]: g for g in dc["groups"]}
    cluster = groups[hvm01["group"]]
    assert (cluster["label"], cluster["kind"], cluster["status"]) == (
        "hvm-prod",
        "cluster",
        "error",
    )
    assert cluster["detail"].startswith("hvm-mgr")
    assert (
        "SimpliVity SVT-Lisboa: OmniStack 4.2.1 · Arbiter 10.20.0.50 not connected"
        in (cluster["detail"])
    )
    assert groups[edge01["group"]]["label"] == "SimpliVity SVT-Edge"
    # SVT-Lisboa's nodes are drawn in hvm-prod: no empty group for it.
    assert not any(g["label"] == "SimpliVity SVT-Lisboa" for g in dc["groups"])
    fabric = groups[nodes["mds-a"]["group"]]
    assert (fabric["kind"], fabric["label"]) == ("fabric", "Fabric mds-a VSAN 10")

    def link(a: str, b: str, kind: str):
        ida = nodes[a]["id"] if a in nodes else a
        idb = nodes[b]["id"] if b in nodes else b
        found = [
            e for e in dc["edges"] if {e["source"], e["target"]} == {ida, idb} and e["kind"] == kind
        ]
        assert len(found) == 1, (a, b, kind)
        return found[0]

    up = link("leaf-01", "spine-01", "ethernet")
    assert up["links"][0]["status"] == "ok" and up["links"][0]["detail"] == "LLDP"
    ports = {
        (lk["source_port"], lk["target_port"])
        if up["source"] == nodes["leaf-01"]["id"]
        else (lk["target_port"], lk["source_port"])
        for lk in up["links"]
    }
    assert ports == {("Ethernet1/49", "Ethernet1/1")}

    nic = link("hvm01.lab.local", "leaf-01", "ethernet")
    host_first = nic["source"] == hvm01["id"]
    lk = nic["links"][0]
    assert (lk["source_port"], lk["target_port"]) == (
        ("ens1f0", "Ethernet1/5") if host_first else ("Ethernet1/5", "ens1f0")
    )
    assert lk["detail"] == "b4:7a:f1:00:21:01"
    # what the NIC carries
    assert (lk["vlans"], lk["roles"]) == (["10", "120"], ["management", "vm"])
    # an iSCSI uplink: its own kind of edge, with its VLAN
    iscsi = link("hvm02.lab.local", "leaf-02", "iscsi")
    assert (iscsi["links"][0]["vlans"], iscsi["links"][0]["roles"]) == (["30"], ["iscsi"])
    assert {iscsi["links"][0]["source_port"], iscsi["links"][0]["target_port"]} == {
        "vmnic4",
        "Ethernet1/7",
    }
    # Seen by the switch and by the host: one cable, one link (the host's view, which knows
    # the VLANs), noted as confirmed by the switch.
    leaf2 = link("hvm01.lab.local", "leaf-02", "ethernet")
    (lk,) = leaf2["links"]
    assert {lk["source_port"], lk["target_port"]} == {"ens1f1", "Ethernet1/5"}
    assert lk["detail"] == "b4:7a:f1:00:21:02 · seen by switch (LLDP)"
    link("fw-edge", "spine-01", "ethernet")

    hba = link("hvm01.lab.local", "mds-a", "fc")
    assert any(lk["detail"] == "21:00:f4:e9:d4:a1:b2:c3" for lk in hba["links"])
    target = link("mds-a", "ontap-lab", "fc")
    (lk,) = target["links"]
    assert lk["detail"] == "fabric mds-a VSAN 10 · LIF fc_n1_0e · 20:01:00:a0:98:00:00:01"
    assert {lk["source_port"], lk["target_port"]} == {"fc1/9", "ontap-01 0e"}

    to_array = link(hvm01["group"], "ontap-lab", "storage")
    lk = next(x for x in to_array["links"] if x["detail"] == "NFS")
    assert "nfs_ds01" in (lk["source_port"], lk["target_port"])
    assert "svm_nfs:vm_ds01" in (lk["source_port"], lk["target_port"])
    assert lk["detail"] == "NFS"
    # the iSCSI sessions: the host adapter to the array's LIF (the SVM's iSCSI interface)
    (lk,) = [x for x in to_array["links"] if x["roles"] == ["iscsi"]]
    assert lk["detail"] == "iSCSI 10.0.2.11:3260"
    assert {lk["source_port"], lk["target_port"]} == {
        "hvm02.lab.local vmhba64",
        "svm_san:iscsi_n1_a",
    }

    # The host panel: each port, what it carries and where it is plugged in.
    hvm02 = nodes["hvm02.lab.local"]
    ports = {p["name"]: p for p in hvm02["ports"]}
    assert (ports["vmnic4"]["switch"], ports["vmnic4"]["switch_port"]) == ("leaf-02", "Ethernet1/7")
    assert (ports["vmnic4"]["vlans"], ports["vmnic4"]["roles"]) == (["30"], ["iscsi"])
    assert ports["vmnic5"]["status"] == "down" and ports["vmnic5"]["switch"] is None
    assert ports["vmhba64"]["kind"] == "iscsi"
    assert ports["vmhba64"]["targets"] == [
        "10.0.2.11:3260 → ontap-lab (svm_san:iscsi_n1_a)",
        "10.9.9.9:3260",
    ]
    assert hvm02["vmkernels"][0]["name"] == "vmk2"
    assert hvm02["vmkernels"][0]["uplinks"] == ["vmnic4"]
    assert nodes["hvm01.lab.local"]["ports"][2] | {} == {
        **nodes["hvm01.lab.local"]["ports"][2],
        "name": "fc0",
        "kind": "fc",
        "switch": "mds-a",
        "switch_port": "fc1/3",
    }

    assert dc["counts"]["vms"] == 5 and dc["counts"]["compute"] == 4
    assert dc["counts"]["links"] == sum(len(e["links"]) for e in dc["edges"])

    # Positions of this diagram are saved apart from the network map's.
    key = "dc:" + hvm01["id"]
    r = await client.put(
        "/api/v1/topology/positions",
        json={
            "positions": [
                {"key": key, "x": 10, "y": 20},
                {"key": f"device:{ids['spine-01']}", "x": 1, "y": 2},
            ]
        },
        headers=admin_headers,
    )
    assert r.status_code == 204
    dc = (await client.get("/api/v1/topology/datacenter", headers=admin_headers)).json()
    h = next(n for n in dc["nodes"] if n["id"] == hvm01["id"])
    assert (h["x"], h["y"]) == (10, 20)
    r = await client.delete("/api/v1/topology/positions?map=datacenter", headers=admin_headers)
    assert r.status_code == 204
    dc = (await client.get("/api/v1/topology/datacenter", headers=admin_headers)).json()
    assert next(n for n in dc["nodes"] if n["id"] == hvm01["id"])["x"] is None
    topo = (await client.get("/api/v1/topology", headers=admin_headers)).json()
    assert next(n for n in topo["nodes"] if n["id"] == f"device:{ids['spine-01']}")["x"] == 1


async def test_datacenter_empty_and_auth(client, admin_headers):
    r = await client.get("/api/v1/topology/datacenter", headers=admin_headers)
    assert r.json() == {
        "nodes": [],
        "groups": [],
        "edges": [],
        "sites": [],
        "counts": {"vms": 0, "links": 0},
    }
    assert (await client.get("/api/v1/topology/datacenter")).status_code == 401
