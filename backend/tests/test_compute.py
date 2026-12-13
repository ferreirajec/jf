"""Compute inventory: vCenter discovery (against govmomi's vcsim), parsing of what vcsim
cannot simulate (FC HBAs, CDP/LLDP, NFS and VMFS datastores, VLANs) and the correlation
of hosts and datastores with switches, SAN fabrics and storage arrays."""

import pytest
from pyVmomi import vim

from app.compute.base import (
    ComputeInventory,
    DatastoreInfo,
    HostHba,
    HostInfo,
    HostNic,
    NicPeer,
    VmkernelInfo,
    netapp_naa,
    norm_mac,
    norm_naa,
    norm_wwn,
)
from app.compute.service import store_compute
from app.compute.vcenter import Datacenter, Obj, parse
from app.db.session import SessionLocal
from app.models import Device, DeviceNeighbor, SanLogin, StorageLun
from tests import vcsim
from tests.test_discovery import _credential, _device
from tests.test_storage import _array, _discover_now

PortPolicy = vim.dvs.VmwareDistributedVirtualSwitch.VmwarePortConfigPolicy

VC_CRED = {
    "name": "vcenter-ro",
    "kind": "api",
    "username": vcsim.USERNAME,
    "password": vcsim.PASSWORD,
}


async def _vcenter(client, headers, server, discover=True, cid=None, **extra) -> int:
    cid = cid or await _credential(client, headers, VC_CRED)
    device = await _device(
        client,
        headers,
        **{"hostname": "vcenter-lab", **extra},
        vendor="VMware",
        device_type="hypervisor",
        api_credential_id=cid,
        api_port=server.port,
        api_platform="vmware_vcenter",
        api_verify_tls=False,
    )
    if discover:
        run = await _discover_now(device["id"])
        assert run.status == "success", run.error
    return device["id"]


# --- helpers ------------------------------------------------------------------------------


def test_identifiers():
    assert norm_wwn(0x2100F4E9D4A1B2C3) == "21:00:f4:e9:d4:a1:b2:c3"
    # vSphere gives WWNs as signed 64-bit integers
    assert norm_wwn(-0x5FFF0B162B5E4D3D) == "a0:00:f4:e9:d4:a1:b2:c3"
    assert norm_wwn("21:00:F4:E9:D4:A1:B2:C3") == "21:00:f4:e9:d4:a1:b2:c3"
    assert norm_wwn("C003FF4A1B2C0000") == "c0:03:ff:4a:1b:2c:00:00"
    assert norm_wwn("nope") is None
    assert norm_mac("00-50-56-AA-BB-01") == "00:50:56:aa:bb:01"
    assert norm_mac("0050.56aa.bb01") == "00:50:56:aa:bb:01"
    assert norm_mac("") is None
    assert netapp_naa("wtMV]$Kl8Hlo") == "naa.600a0980" + b"wtMV]$Kl8Hlo".hex()
    assert norm_naa("NAA.600A098038304437") == "naa.600a098038304437"
    assert norm_naa("600A0980383044374B2B4F4A6B2D7A51") == "naa.600a0980383044374b2b4f4a6b2d7a51"


# --- parsing what vcsim does not simulate -------------------------------------------------


def _synthetic() -> Datacenter:
    host = vim.HostSystem("host-10")
    cluster = vim.ClusterComputeResource("domain-c7")
    nfs_ds, vmfs_ds = vim.Datastore("datastore-20"), vim.Datastore("datastore-21")
    dvpg, uplinks = (
        vim.dvs.DistributedVirtualPortgroup("dvportgroup-30"),
        vim.dvs.DistributedVirtualPortgroup("dvportgroup-31"),
    )
    dvs = vim.dvs.VmwareDistributedVirtualSwitch("dvs-29")
    folder_prod, folder_sql = vim.Folder("group-v40"), vim.Folder("group-v41")
    pnic = vim.host.PhysicalNic
    trunk = vim.dvs.VmwareDistributedVirtualSwitch.TrunkVlanSpec(
        vlanId=[vim.NumericRange(start=0, end=4094)]
    )
    vlan = vim.dvs.VmwareDistributedVirtualSwitch.VlanIdSpec(vlanId=120)
    return Datacenter(
        name="Lisboa",
        ref="datacenter-2",
        vm_root="group-v3",
        clusters=[
            Obj(
                "domain-c7",
                "vim.ClusterComputeResource",
                {
                    "name": "Prod",
                    "summary": vim.ClusterComputeResource.Summary(
                        numHosts=1, totalCpu=96000, totalMemory=1024**4
                    ),
                    "configurationEx": vim.cluster.ConfigInfoEx(
                        dasConfig=vim.cluster.DasConfigInfo(enabled=True),
                        drsConfig=vim.cluster.DrsConfigInfo(enabled=False),
                    ),
                },
            )
        ],
        hosts=[
            Obj(
                "host-10",
                "vim.HostSystem",
                {
                    "name": "esx01.lab.local",
                    "parent": cluster,
                    "summary.hardware": vim.host.Summary.HardwareSummary(
                        vendor="HPE",
                        model="ProLiant DL380 Gen10",
                        uuid="30393137-3536-5a43-4a30-303130303052",
                        cpuModel="Intel(R) Xeon(R) Gold 6248R",
                        cpuMhz=3000,
                        numCpuPkgs=2,
                        numCpuCores=48,
                        numCpuThreads=96,
                        memorySize=512 * 1024**3,
                        otherIdentifyingInfo=[
                            vim.host.SystemIdentificationInfo(
                                identifierValue="CZJ0010R0X",
                                identifierType=vim.ElementDescription(key="ServiceTag"),
                            )
                        ],
                    ),
                    "summary.config.product": vim.AboutInfo(
                        fullName="VMware ESXi 7.0.3 build-21930508", version="7.0.3"
                    ),
                    "runtime.connectionState": "connected",
                    "runtime.powerState": "poweredOn",
                    "runtime.inMaintenanceMode": False,
                    "config.network.pnic": [
                        pnic(
                            device=f"vmnic{i}",
                            key=f"key-vim.host.PhysicalNic-vmnic{i}",
                            mac=f"F4:03:43:AA:BB:0{i}",
                            linkSpeed=pnic.LinkSpeedDuplex(speedMb=25000, duplex=True)
                            if i < 3
                            else None,
                        )
                        for i in range(4)
                    ],
                    "config.network.vnic": [
                        vim.host.VirtualNic(
                            device="vmk1",
                            portgroup="vMotion",
                            spec=vim.host.VirtualNic.Specification(
                                ip=vim.host.IpConfig(ipAddress="10.20.0.11")
                            ),
                        ),
                        vim.host.VirtualNic(
                            device="vmk0",
                            portgroup="Management Network",
                            spec=vim.host.VirtualNic.Specification(
                                ip=vim.host.IpConfig(ipAddress="10.10.0.11")
                            ),
                        ),
                        vim.host.VirtualNic(
                            device="vmk2",
                            portgroup="iSCSI-A",
                            spec=vim.host.VirtualNic.Specification(
                                ip=vim.host.IpConfig(ipAddress="10.0.2.101"), mtu=9000
                            ),
                        ),
                    ],
                    "config.network.vswitch": [
                        vim.host.VirtualSwitch(
                            name="vSwitch0", pnic=["key-vim.host.PhysicalNic-vmnic0"]
                        ),
                        vim.host.VirtualSwitch(
                            name="vSwitch1", pnic=["key-vim.host.PhysicalNic-vmnic3"]
                        ),
                    ],
                    "config.virtualNicManagerInfo.netConfig": [
                        vim.host.VirtualNicManager.NetConfig(
                            nicType="management",
                            candidateVnic=[
                                vim.host.VirtualNic(
                                    device="vmk0", key="key-vim.host.VirtualNic-vmk0"
                                )
                            ],
                            selectedVnic=["key-vim.host.VirtualNic-vmk0"],
                        ),
                        vim.host.VirtualNicManager.NetConfig(
                            nicType="vmotion",
                            candidateVnic=[
                                vim.host.VirtualNic(
                                    device="vmk1", key="key-vim.host.VirtualNic-vmk1"
                                )
                            ],
                            selectedVnic=["key-vim.host.VirtualNic-vmk1"],
                        ),
                    ],
                    "config.network.proxySwitch": [
                        vim.host.HostProxySwitch(
                            dvsName="DSwitch-Prod",
                            pnic=[
                                "key-vim.host.PhysicalNic-vmnic1",
                                "key-vim.host.PhysicalNic-vmnic2",
                            ],
                        )
                    ],
                    "config.network.portgroup": [
                        vim.host.PortGroup(
                            spec=vim.host.PortGroup.Specification(
                                name="VM Network", vlanId=0, vswitchName="vSwitch0"
                            )
                        ),
                        vim.host.PortGroup(
                            spec=vim.host.PortGroup.Specification(
                                name="Backup", vlanId=4095, vswitchName="vSwitch0"
                            )
                        ),
                        vim.host.PortGroup(
                            spec=vim.host.PortGroup.Specification(
                                name="Management Network", vlanId=10, vswitchName="vSwitch0"
                            )
                        ),
                        vim.host.PortGroup(
                            spec=vim.host.PortGroup.Specification(
                                name="vMotion", vlanId=20, vswitchName="vSwitch0"
                            )
                        ),
                        vim.host.PortGroup(
                            spec=vim.host.PortGroup.Specification(
                                name="iSCSI-A", vlanId=30, vswitchName="vSwitch1"
                            ),
                            computedPolicy=vim.host.NetworkPolicy(
                                nicTeaming=vim.host.NetworkPolicy.NicTeamingPolicy(
                                    nicOrder=vim.host.NetworkPolicy.NicOrderPolicy(
                                        activeNic=["vmnic3"]
                                    )
                                )
                            ),
                        ),
                    ],
                    "config.storageDevice.hostBusAdapter": [
                        vim.host.FibreChannelHba(
                            device="vmhba2",
                            model="QLogic QLE2742",
                            status="online",
                            portWorldWideName=0x2100F4E9D4A1B2C3,
                            nodeWorldWideName=0x2000F4E9D4A1B2C3,
                        ),
                        vim.host.FibreChannelHba(
                            device="vmhba3",
                            model="QLogic QLE2742",
                            status="linkdown",
                            portWorldWideName=0x2100F4E9D4A1B2C4,
                        ),
                        vim.host.InternetScsiHba(
                            device="vmhba64",
                            model="iSCSI Software Adapter",
                            status="online",
                            iScsiName="iqn.1998-01.com.vmware:esx01",
                            configuredSendTarget=[
                                vim.host.InternetScsiHba.SendTarget(address="10.0.2.11", port=3260),
                                vim.host.InternetScsiHba.SendTarget(address="10.0.2.12"),
                            ],
                        ),
                        vim.host.BlockHba(device="vmhba0", model="Smart Array P408i-a"),
                    ],
                    "vm": [vim.VirtualMachine("vm-50")],
                },
            )
        ],
        iscsi_bound={"host-10": {"vmhba64": [("vmk2", "vmnic3")]}},
        hints={
            "host-10": [
                pnic.NetworkHint(
                    device="vmnic1",
                    connectedSwitchPort=pnic.CdpInfo(
                        devId="leaf-01(FDO21120U8N)",
                        portId="Ethernet1/5",
                        address="10.0.0.11",
                        hardwarePlatform="N9K-C93180YC-FX",
                        vlan=120,
                    ),
                ),
                pnic.NetworkHint(
                    device="vmnic2",
                    lldpInfo=pnic.LldpInfo(
                        chassisId="00:2a:6a:11:22:33",
                        portId="Ethernet1/5",
                        parameter=[
                            vim.KeyAnyValue(key="System Name", value="leaf-02.lab.local"),
                            vim.KeyAnyValue(key="Management Address", value="10.0.0.12"),
                        ],
                    ),
                ),
            ]
        },
        vms=[
            Obj(
                "vm-50",
                "vim.VirtualMachine",
                {
                    "name": "sql01",
                    "parent": folder_sql,
                    "config.uuid": "4211a3c5-0000-1111-2222-333344445555",
                    "config.instanceUuid": "5011a3c5-0000-1111-2222-333344445555",
                    "config.template": False,
                    "config.guestFullName": "Microsoft Windows Server 2022 (64-bit)",
                    "config.version": "vmx-19",
                    "config.hardware.numCPU": 8,
                    "config.hardware.memoryMB": 65536,
                    "config.hardware.device": [
                        vim.vm.device.VirtualVmxnet3(
                            key=4000,
                            deviceInfo=vim.Description(label="Network adapter 1"),
                            macAddress="00:50:56:9A:00:01",
                            backing=vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo(
                                port=vim.dvs.PortConnection(portgroupKey="dvportgroup-30")
                            ),
                            connectable=vim.vm.device.VirtualDevice.ConnectInfo(connected=True),
                        ),
                        vim.vm.device.VirtualDisk(
                            key=2000,
                            deviceInfo=vim.Description(label="Hard disk 1"),
                            capacityInBytes=100 * 1024**3,
                            backing=vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
                                fileName="[nfs_ds01] sql01/sql01.vmdk",
                                datastore=nfs_ds,
                                thinProvisioned=True,
                            ),
                        ),
                        vim.vm.device.VirtualDisk(
                            key=2001,
                            deviceInfo=vim.Description(label="Hard disk 2"),
                            capacityInBytes=500 * 1024**3,
                            backing=vim.vm.device.VirtualDisk.FlatVer2BackingInfo(
                                fileName="[vmfs_sql] sql01/sql01_1.vmdk",
                                thinProvisioned=False,
                            ),
                        ),
                    ],
                    "runtime.powerState": "poweredOn",
                    "runtime.host": host,
                    "guest.hostName": "sql01.lab.local",
                    "guest.ipAddress": "10.30.0.21",
                    "guest.net": [
                        vim.vm.GuestInfo.NicInfo(
                            deviceConfigId=4000,
                            ipAddress=["10.30.0.21", "fe80::250:56ff:fe9a:1", "10.30.0.22"],
                        )
                    ],
                    "guest.toolsRunningStatus": "guestToolsRunning",
                    "summary.storage.committed": 300 * 1024**3,
                    "summary.storage.uncommitted": 100 * 1024**3,
                    "datastore": [nfs_ds, vmfs_ds],
                    "network": [dvpg],
                },
            )
        ],
        folders=[
            Obj("group-v40", "vim.Folder", {"name": "Prod", "parent": vim.Folder("group-v3")}),
            Obj("group-v41", "vim.Folder", {"name": "SQL", "parent": folder_prod}),
        ],
        datastores=[
            Obj(
                "datastore-20",
                "vim.Datastore",
                {
                    "name": "nfs_ds01",
                    "summary": vim.Datastore.Summary(
                        type="NFS", capacity=4 * 1024**4, freeSpace=1024**4, accessible=True
                    ),
                    "info": vim.host.NasDatastoreInfo(
                        nas=vim.host.NasVolume(remoteHost="10.0.0.50", remotePath="/vm_ds01/")
                    ),
                    "host": [vim.Datastore.HostMount(key=host)],
                    "vm": [vim.VirtualMachine("vm-50")],
                },
            ),
            Obj(
                "datastore-21",
                "vim.Datastore",
                {
                    "name": "vmfs_sql",
                    "summary": vim.Datastore.Summary(type="VMFS", capacity=600 * 1024**3),
                    "info": vim.host.VmfsDatastoreInfo(
                        vmfs=vim.host.VmfsVolume(
                            local=False,
                            extent=[vim.host.ScsiDisk.Partition(diskName="NAA.600A0980ABCD")],
                        )
                    ),
                    "host": [vim.Datastore.HostMount(key=host)],
                },
            ),
        ],
        networks=[
            Obj("network-5", "vim.Network", {"name": "VM Network", "host": [host]}),
            Obj("network-6", "vim.Network", {"name": "Backup", "host": [host]}),
            Obj(
                "dvportgroup-30",
                "vim.dvs.DistributedVirtualPortgroup",
                {"name": "VLAN120-SQL", "vm": [vim.VirtualMachine("vm-50")]},
            ),
            Obj(
                "dvportgroup-31",
                "vim.dvs.DistributedVirtualPortgroup",
                {"name": "DSwitch-Prod-Uplinks"},
            ),
        ],
        portgroups=[
            Obj(
                "dvportgroup-30",
                "vim.dvs.DistributedVirtualPortgroup",
                {
                    "key": "dvportgroup-30",
                    "config.defaultPortConfig": PortPolicy(vlan=vlan),
                    "config.distributedVirtualSwitch": dvs,
                },
            ),
            Obj(
                "dvportgroup-31",
                "vim.dvs.DistributedVirtualPortgroup",
                {
                    "key": "dvportgroup-31",
                    "config.defaultPortConfig": PortPolicy(vlan=trunk),
                    "config.distributedVirtualSwitch": dvs,
                },
            ),
        ],
        switches=[
            Obj(
                "dvs-29",
                "vim.dvs.VmwareDistributedVirtualSwitch",
                {"name": "DSwitch-Prod", "config.uplinkPortgroup": [uplinks]},
            )
        ],
    )


def test_parse_vsphere_objects():
    inv = parse([_synthetic()])
    (cluster,) = inv.clusters
    assert (cluster.name, cluster.datacenter, cluster.host_count) == ("Prod", "Lisboa", 1)
    assert (cluster.ha_enabled, cluster.drs_enabled) == (True, False)

    (host,) = inv.hosts
    assert host.cluster == "Prod"
    assert host.serial_number == "CZJ0010R0X"  # from the ServiceTag (pre-6.7 hosts)
    assert host.management_ip == "10.10.0.11"  # vmk0 wins over vmk1
    assert (host.cpu_sockets, host.cpu_cores, host.memory_bytes) == (2, 48, 512 * 1024**3)
    assert host.hypervisor == "VMware ESXi 7.0.3 build-21930508"
    assert host.power_state == "on" and host.vm_count == 1
    nics = {n.name: n for n in host.nics}
    assert nics["vmnic0"].switch == "vSwitch0" and nics["vmnic0"].peer is None
    assert nics["vmnic1"].switch == "DSwitch-Prod"
    assert nics["vmnic1"].mac == "f4:03:43:aa:bb:01"
    assert nics["vmnic1"].peer == NicPeer(
        protocol="cdp",
        system="leaf-01(FDO21120U8N)",
        port="Ethernet1/5",
        address="10.0.0.11",
        platform="N9K-C93180YC-FX",
        vlan=120,
    )
    assert nics["vmnic2"].peer.protocol == "lldp"
    assert nics["vmnic2"].peer.system == "leaf-02.lab.local"
    assert nics["vmnic2"].peer.chassis_id == "00:2a:6a:11:22:33"
    assert nics["vmnic3"].link_up is False and nics["vmnic3"].speed_mbps is None
    hbas = {h.name: h for h in host.hbas}
    assert hbas["vmhba2"] == HostHba(
        name="vmhba2",
        kind="fc",
        wwpn="21:00:f4:e9:d4:a1:b2:c3",
        wwnn="20:00:f4:e9:d4:a1:b2:c3",
        model="QLogic QLE2742",
        status="online",
    )
    assert hbas["vmhba64"].kind == "iscsi"
    assert hbas["vmhba64"].iqn == "iqn.1998-01.com.vmware:esx01"
    assert hbas["vmhba64"].targets == ["10.0.2.11:3260", "10.0.2.12:3260"]
    assert hbas["vmhba64"].bound_nics == ["vmk2"]
    # what each uplink carries: port groups, VLANs and roles (VMkernel services, VM traffic)
    assert nics["vmnic0"].portgroups == ["Backup", "Management Network", "VM Network", "vMotion"]
    assert nics["vmnic0"].vlans == ["10", "20", "trunk"]
    assert nics["vmnic0"].roles == ["management", "vm", "vmotion"]
    assert (nics["vmnic3"].portgroups, nics["vmnic3"].vlans, nics["vmnic3"].roles) == (
        ["iSCSI-A"],
        ["30"],
        ["iscsi"],
    )
    assert nics["vmnic1"].portgroups == ["VLAN120-SQL"]
    assert (nics["vmnic1"].vlans, nics["vmnic1"].roles) == (["120"], ["vm"])
    vmks = {v.name: v for v in host.vmkernels}
    assert (vmks["vmk0"].services, vmks["vmk0"].vlan, vmks["vmk0"].uplinks) == (
        ["management"],
        "10",
        ["vmnic0"],
    )
    assert vmks["vmk2"] == VmkernelInfo(
        name="vmk2",
        ip="10.0.2.101",
        portgroup="iSCSI-A",
        vlan="30",
        switch="vSwitch1",
        mtu=9000,
        services=["iscsi"],
        uplinks=["vmnic3"],
    )
    assert hbas["vmhba0"].kind == "local"

    (vm,) = inv.vms
    assert vm.folder == "Prod/SQL"
    assert (vm.host, vm.cluster, vm.power_state) == ("esx01.lab.local", "Prod", "on")
    assert vm.ip_addresses == ["10.30.0.21", "10.30.0.22"]  # link-local left out
    assert vm.memory_bytes == 64 * 1024**3
    assert (vm.provisioned_bytes, vm.used_bytes) == (400 * 1024**3, 300 * 1024**3)
    assert vm.nics[0].network == "VLAN120-SQL" and vm.nics[0].mac == "00:50:56:9a:00:01"
    assert [(d.datastore, d.thin) for d in vm.disks] == [("nfs_ds01", True), ("vmfs_sql", False)]
    assert vm.datastores == ["nfs_ds01", "vmfs_sql"]
    assert vm.networks == ["VLAN120-SQL"]

    stores = {d.name: d for d in inv.datastores}
    assert (stores["nfs_ds01"].remote_host, stores["nfs_ds01"].remote_path) == (
        "10.0.0.50",
        "/vm_ds01/",
    )
    assert stores["nfs_ds01"].hosts == ["esx01.lab.local"]
    assert stores["vmfs_sql"].devices == ["naa.600a0980abcd"]

    nets = {n.name: n for n in inv.networks}
    assert (nets["VM Network"].kind, nets["VM Network"].vlan) == ("standard", None)
    assert nets["Backup"].vlan == "trunk"
    assert nets["VLAN120-SQL"].kind == "distributed"
    assert (nets["VLAN120-SQL"].switch, nets["VLAN120-SQL"].vlan) == ("DSwitch-Prod", "120")
    assert nets["VLAN120-SQL"].vm_count == 1
    assert (nets["DSwitch-Prod-Uplinks"].kind, nets["DSwitch-Prod-Uplinks"].vlan) == (
        "uplink",
        "0-4094",
    )


# --- discovery against vcsim --------------------------------------------------------------


async def test_vcenter_discovery(client, admin_headers, vcsim_server):
    r = await client.get("/api/v1/devices/api-platforms", headers=admin_headers)
    assert "vmware_vcenter" in r.json()

    device_id = await _vcenter(client, admin_headers, vcsim_server)
    d = (await client.get(f"/api/v1/devices/{device_id}", headers=admin_headers)).json()
    assert d["status"] == "online"
    assert (d["vendor"], d["model"], d["device_type"]) == ("VMware", "vCenter Server", "hypervisor")
    assert d["firmware_version"]
    r = await client.get(f"/api/v1/devices/{device_id}/discovery-runs", headers=admin_headers)
    assert r.json()[0]["plugin"] == "api_vmware_vcenter"

    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert [m["hostname"] for m in s["managers"]] == ["vcenter-lab"]
    assert s["managers"][0]["platform"] == "vmware_vcenter"
    assert (s["clusters"], s["hosts"]) == (1, 3)
    assert s["vms"] == 4 and s["vms_on"] == 4
    assert s["cpu_cores"] > 0 and s["memory_bytes"] > 0
    assert s["datastores"] == 1 and s["datastore_capacity_bytes"] > 0
    assert s["networks"] >= 2

    (cluster,) = (await client.get("/api/v1/compute/clusters", headers=admin_headers)).json()
    assert (cluster["name"], cluster["datacenter"], cluster["host_count"]) == ("DC0_C0", "DC0", 2)
    assert cluster["vm_count"] == 2
    assert cluster["manager"] == "vcenter-lab"

    hosts = (await client.get("/api/v1/compute/hosts", headers=admin_headers)).json()
    assert [h["name"] for h in hosts] == ["DC0_C0_H0", "DC0_C0_H1", "DC0_H0"]
    h = hosts[0]
    assert h["cluster"] == "DC0_C0" and hosts[2]["cluster"] is None
    assert h["hypervisor"].startswith("VMware ESXi")
    assert h["connection_state"] == "connected"
    assert sum(x["vm_count"] for x in hosts) == 4  # vcsim places cluster VMs freely
    assert [n["name"] for n in h["nics"]] == ["vmnic0", "vmnic1"]
    assert h["nics"][0]["switch"] == "vSwitch0"
    assert {a["name"] for a in h["hbas"]} >= {"vmhba0"}
    r = await client.get(f"/api/v1/compute/hosts/{h['id']}", headers=admin_headers)
    assert r.json()["name"] == "DC0_C0_H0"
    r = await client.get("/api/v1/compute/hosts?cluster=DC0_C0&q=h1", headers=admin_headers)
    assert [x["name"] for x in r.json()] == ["DC0_C0_H1"]

    r = await client.get("/api/v1/compute/vms?limit=3", headers=admin_headers)
    page = r.json()
    assert page["total"] == 4 and len(page["items"]) == 3
    vm = page["items"][0]
    assert vm["name"] == "DC0_C0_RP0_VM0"
    assert vm["power_state"] == "on" and vm["host"] and vm["cluster"] == "DC0_C0"
    assert vm["disks"][0]["datastore"] == "LocalDS_0"
    assert vm["nics"][0]["mac"] and vm["nics"][0]["network"]
    r = await client.get("/api/v1/compute/vms?offset=3", headers=admin_headers)
    assert len(r.json()["items"]) == 1
    r = await client.get("/api/v1/compute/vms?host=DC0_H0", headers=admin_headers)
    assert [v["name"] for v in r.json()["items"]] == ["DC0_H0_VM0", "DC0_H0_VM1"]
    r = await client.get("/api/v1/compute/vms?datastore=LocalDS_0&limit=1", headers=admin_headers)
    assert r.json()["total"] == 4 and len(r.json()["items"]) == 1
    r = await client.get("/api/v1/compute/vms?power_state=off", headers=admin_headers)
    assert r.json()["total"] == 0
    mac = vm["nics"][0]["mac"]
    r = await client.get(f"/api/v1/compute/vms?q={mac.upper()}", headers=admin_headers)
    assert [v["name"] for v in r.json()["items"]] == [vm["name"]]
    r = await client.get(f"/api/v1/compute/vms/{vm['id']}", headers=admin_headers)
    assert r.json()["uuid"] == vm["uuid"]
    r = await client.get("/api/v1/compute/vms/999999", headers=admin_headers)
    assert r.status_code == 404

    (ds,) = (await client.get("/api/v1/compute/datastores", headers=admin_headers)).json()
    assert ds["name"] == "LocalDS_0" and ds["kind"] == "local" and ds["vm_count"] == 4
    assert len(ds["hosts"]) == 3
    nets = {
        n["name"]: n
        for n in (await client.get("/api/v1/compute/networks", headers=admin_headers)).json()
    }
    assert nets["VM Network"]["kind"] == "standard"
    assert nets["DC0_DVPG0"]["kind"] == "distributed" and nets["DC0_DVPG0"]["switch"] == "DVS0"
    assert nets["DC0_DVPG0"]["vm_count"] == 4
    assert any(n["kind"] == "uplink" for n in nets.values())

    # A second discovery replaces the inventory rather than adding to it.
    run = await _discover_now(device_id)
    assert run.status == "success"
    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert (s["hosts"], s["vms"]) == (3, 4)

    # Deleting the manager takes its inventory with it.
    r = await client.delete(f"/api/v1/devices/{device_id}", headers=admin_headers)
    assert r.status_code == 204
    s = (await client.get("/api/v1/compute/summary", headers=admin_headers)).json()
    assert s["managers"] == []


async def test_vcenter_discovery_errors(client, admin_headers, vcsim_server):
    bad = await _credential(client, admin_headers, {**VC_CRED, "name": "bad", "password": "x"})
    device_id = await _vcenter(client, admin_headers, vcsim_server, discover=False, cid=bad)
    run = await _discover_now(device_id)
    assert run.status == "failed"
    assert run.error == "API: login refused: incorrect user name or password"
    assert "x" not in run.error.split(": ", 2)[-1].split()  # the password is never shown

    good = await _credential(client, admin_headers, VC_CRED)
    device = await _device(
        client,
        admin_headers,
        hostname="vc-tls",
        device_type="hypervisor",
        api_credential_id=good,
        api_port=vcsim_server.port,
        api_platform="vmware_vcenter",
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert "certificate" in run.error.lower()

    device = await _device(
        client,
        admin_headers,
        hostname="vc-closed",
        device_type="hypervisor",
        api_credential_id=good,
        api_port=1,
        api_platform="vmware_vcenter",
        api_verify_tls=False,
    )
    run = await _discover_now(device["id"])
    assert run.status == "failed"
    assert run.error.startswith("API: cannot reach 127.0.0.1:1")


async def test_compute_platform_validation(client, admin_headers):
    r = await client.post(
        "/api/v1/devices",
        headers=admin_headers,
        json={
            "hostname": "vc",
            "management_ip": "10.0.0.5",
            "vendor": "VMware",
            "device_type": "hypervisor",
            "api_platform": "vmware_vsphere_typo",
        },
    )
    assert r.status_code == 422
    assert "vmware_vcenter" in r.text


# --- connections --------------------------------------------------------------------------


async def test_connections(client, admin_headers, ontap_sim):
    """Host NICs to switch ports (hypervisor CDP/LLDP and the switch's own neighbour
    table), FC HBAs to SAN switch ports, datastores to ONTAP volumes and LUNs, hosts to
    the physical servers in the inventory."""
    array_id = await _array(client, admin_headers, ontap_sim)
    async with SessionLocal() as db:
        lun = (await db.execute(StorageLun.__table__.select())).first()
        serial = lun.serial_number
        assert serial and len(serial) == 12

    leaf1 = await _device(client, admin_headers, hostname="leaf-01", management_ip="10.0.0.11")
    leaf2 = await _device(client, admin_headers, hostname="leaf-02", management_ip="10.0.0.12")
    leaf3 = await _device(client, admin_headers, hostname="leaf-03", management_ip="10.0.0.13")
    mds = await _device(
        client, admin_headers, hostname="mds-a", management_ip="10.0.0.21", device_type="san-switch"
    )
    server = await _device(
        client,
        admin_headers,
        hostname="rack1-u12",
        management_ip="10.9.0.12",
        device_type="server",
        serial_number="CZJ0010R0X",
    )
    manager = await _device(
        client,
        admin_headers,
        hostname="vcenter-prod",
        management_ip="10.10.0.5",
        vendor="VMware",
        device_type="hypervisor",
        api_platform="vmware_vcenter",
    )
    inventory = ComputeInventory(
        hosts=[
            HostInfo(
                name="esx01.lab.local",
                serial_number="CZJ0010R0X",
                nics=[
                    # the hypervisor sees the switch (CDP), the switch agrees (LLDP)
                    HostNic(
                        name="vmnic0",
                        mac="f4:03:43:aa:bb:00",
                        link_up=True,
                        peer=NicPeer(protocol="cdp", system="leaf-01(FDO1)", port="Eth1/5"),
                    ),
                    # only the hypervisor sees it; the switch is found by its address
                    HostNic(
                        name="vmnic1",
                        mac="f4:03:43:aa:bb:01",
                        link_up=True,
                        peer=NicPeer(
                            protocol="lldp",
                            system="unknown-name",
                            address="10.0.0.12",
                            port="Ethernet1/5",
                            vlan=120,
                        ),
                    ),
                    # only the switch sees it (by MAC: LLDP port id)
                    HostNic(name="vmnic2", mac="f4:03:43:aa:bb:02", link_up=True),
                    HostNic(name="vmnic3", mac="f4:03:43:aa:bb:03", link_up=False),
                    HostNic(name="vmnic4", mac="f4:03:43:aa:bb:04", link_up=True),
                ],
                hbas=[
                    HostHba(
                        name="vmhba2", kind="fc", wwpn="21:00:f4:e9:d4:a1:b2:c3", status="online"
                    ),
                    HostHba(
                        name="vmhba3", kind="fc", wwpn="21:00:f4:e9:d4:a1:b2:c4", status="linkdown"
                    ),
                    HostHba(name="vmhba64", kind="iscsi", iqn="iqn.1998-01.com.vmware:esx01"),
                ],
            ),
            HostInfo(name="esx02.lab.local"),
        ],
        datastores=[
            DatastoreInfo(
                name="nfs_ds01", kind="NFS", remote_host="10.0.0.50", remote_path="/vm_ds01/"
            ),
            DatastoreInfo(
                name="nfs_gone", kind="NFS", remote_host="10.0.0.50", remote_path="/nope"
            ),
            DatastoreInfo(
                name="vmfs_sql",
                kind="VMFS",
                devices=[netapp_naa(serial).upper().replace("NAA", "naa")],
            ),
            DatastoreInfo(
                name="vmfs_other", kind="VMFS", devices=["naa.60000970000197900000533030334545"]
            ),
        ],
    )
    async with SessionLocal() as db:
        await store_compute(db, await db.get(Device, manager["id"]), inventory)
        db.add_all(
            [
                DeviceNeighbor(
                    device_id=leaf1["id"],
                    local_port="Ethernet1/5",
                    remote_system_name="esx01",
                    remote_port="vmnic0",
                    protocol="lldp",
                ),
                DeviceNeighbor(
                    device_id=leaf3["id"],
                    local_port="Ethernet1/7",
                    remote_system_name="localhost",
                    remote_port="F4:03:43:AA:BB:02",
                    protocol="lldp",
                ),
                SanLogin(
                    device_id=mds["id"],
                    port="fc1/3",
                    wwpn="21:00:f4:e9:d4:a1:b2:c3",
                    vsan=10,
                    fabric="10:00:00:27:f8:aa:bb:cc",
                    kind="initiator",
                ),
            ]
        )
        await db.commit()

    r = await client.get("/api/v1/compute/connections", headers=admin_headers)
    rows = r.json()
    net = {c["source_port"]: c for c in rows if c["kind"] == "network"}
    assert net["vmnic0"]["target_device_id"] == leaf1["id"]
    assert net["vmnic0"]["target_name"] == "leaf-01"
    assert net["vmnic0"]["target_port"] == "Eth1/5"
    assert net["vmnic0"]["via"] == ["hypervisor-cdp", "switch-lldp"]
    assert net["vmnic1"]["target_device_id"] == leaf2["id"]
    assert net["vmnic1"]["target_detail"] == "VLAN 120"
    assert net["vmnic1"]["via"] == ["hypervisor-lldp"]
    assert net["vmnic2"]["target_device_id"] == leaf3["id"]
    assert net["vmnic2"]["target_port"] == "Ethernet1/7"
    assert net["vmnic2"]["via"] == ["switch-lldp"]
    assert net["vmnic3"]["status"] == "down"
    assert net["vmnic4"]["status"] == "unmatched" and net["vmnic4"]["target_name"] is None

    san = {c["source_port"]: c for c in rows if c["kind"] == "san"}
    assert set(san) == {"vmhba2", "vmhba3"}  # iSCSI is not a fabric login
    assert san["vmhba2"]["target_device_id"] == mds["id"]
    assert san["vmhba2"]["target_port"] == "fc1/3"
    assert san["vmhba2"]["target_detail"] == "10:00:00:27:f8:aa:bb:cc"
    assert san["vmhba3"]["status"] == "down"

    st = {c["source"]: c for c in rows if c["kind"] == "storage"}
    assert st["nfs_ds01"]["target_device_id"] == array_id
    assert (st["nfs_ds01"]["target_port"], st["nfs_ds01"]["target_detail"]) == (
        "vm_ds01",
        "svm_nfs",
    )
    assert st["nfs_ds01"]["via"] == ["nfs-export"]
    assert st["nfs_gone"]["status"] == "unmatched"
    assert st["vmfs_sql"]["target_device_id"] == array_id
    assert st["vmfs_sql"]["target_port"] == "/vol/sql_data/lun0"
    assert st["vmfs_sql"]["via"] == ["lun-id"]
    assert st["vmfs_other"]["status"] == "unmatched"

    r = await client.get("/api/v1/compute/connections?kind=san", headers=admin_headers)
    assert {c["kind"] for c in r.json()} == {"san"}
    r = await client.get(
        f"/api/v1/compute/connections?device_id={manager['id']}&host=esx02.lab.local",
        headers=admin_headers,
    )
    assert r.json() == []

    hosts = (await client.get("/api/v1/compute/hosts", headers=admin_headers)).json()
    by_name = {h["name"]: h for h in hosts}
    assert by_name["esx01.lab.local"]["server_device_id"] == server["id"]
    assert by_name["esx02.lab.local"]["server_device_id"] is None


async def test_compute_requires_login(client):
    for path in ("summary", "hosts", "vms", "clusters", "datastores", "networks", "connections"):
        r = await client.get(f"/api/v1/compute/{path}")
        assert r.status_code == 401


@pytest.mark.parametrize(
    "platform", ["vmware_vcenter", "microsoft_hyperv", "hpe_morpheus", "hpe_simplivity"]
)
def test_platform_registered(platform):
    from app.compute.drivers import compute_platforms
    from app.storage.drivers import api_platforms

    assert platform in compute_platforms() and platform in api_platforms()
