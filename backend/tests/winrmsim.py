"""A WinRM (WS-Management) endpoint over HTTPS with NTLM, standing in for Hyper-V hosts.

It answers the shell operations pywinrm uses (Create, Command, Send, Receive, Signal,
Delete) and runs the command it is given with real PowerShell (``pwsh``): the script
DataCenter Manager sends on standard input is run unchanged, after a prelude of mock
cmdlets (Get-VM, Get-VMSwitch, Get-Disk, Get-Cluster…) that return the inventory of the
host that was addressed. Every host listens on the same port on its own loopback address:

    127.0.0.1  HV01  node of failover cluster HVCLU01 (lab.local)
    127.0.0.2  HV02  the other node (LBFO team, iSCSI, a VM on an SMB share)
               HV03  a third node, down (never contacted)
    127.0.0.3  HV10  a standalone Hyper-V host (workgroup)
    127.0.0.4  WS01  a Windows server without the Hyper-V module

Needs ``pwsh`` (PowerShell 7) on the PATH, or in $PWSH.

    python -m tests.winrmsim --port 5986
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

DOMAIN = "LAB"
USERNAME = "svc-dcm-hv"
PASSWORD = "winrm-pass-5512"
ADDRESSES = ("127.0.0.1", "127.0.0.2", "127.0.0.3", "127.0.0.4")

NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "a": "http://schemas.xmlsoap.org/ws/2004/08/addressing",
    "w": "http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd",
    "rsp": "http://schemas.microsoft.com/wbem/wsman/1/windows/shell",
}
SHELL_URI = "http://schemas.microsoft.com/wbem/wsman/1/windows/shell"
TRANSFER = "http://schemas.xmlsoap.org/ws/2004/09/transfer"
GiB = 1024**3


def pwsh() -> str | None:
    for candidate in (os.environ.get("PWSH"), shutil.which("pwsh")):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


# --- the inventory of each host ----------------------------------------------------------


def _nic(
    name: str, description: str, mac: str, gbps: int, status: str = "Up", vlan: str = ""
) -> dict:
    return {
        "Name": name,
        "InterfaceDescription": description,
        "MacAddress": mac,
        "Speed": gbps * 1_000_000_000,
        "Status": status,
        "_vlan": vlan,  # the VlanID advanced property of the driver
    }


def _vnic(name: str, switch: str, mac: str, vlan: int = 0) -> dict:
    """A host (management OS) adapter on a virtual switch."""
    return {
        "Name": name,
        "SwitchName": switch,
        "MacAddress": mac,
        "_vlan": {
            "OperationMode": "Access" if vlan else "Untagged",
            "AccessVlanId": vlan,
            "AllowedVlanIdListString": "",
        },
    }


def _ip(alias: str, address: str) -> dict:
    return {"InterfaceAlias": alias, "IPAddress": address}


def _kvp(vm_id: str, os_name: str, fqdn: str) -> dict:
    def item(name: str, data: str) -> str:
        return (
            '<INSTANCE CLASSNAME="Msvm_KvpExchangeDataItem">'
            f'<PROPERTY NAME="Data" TYPE="string"><VALUE>{data}</VALUE></PROPERTY>'
            f'<PROPERTY NAME="Name" TYPE="string"><VALUE>{name}</VALUE></PROPERTY>'
            '<PROPERTY NAME="Source" TYPE="uint16"><VALUE>2</VALUE></PROPERTY>'
            "</INSTANCE>"
        )

    return {
        "SystemName": vm_id.upper(),
        "GuestIntrinsicExchangeItems": [
            item("FullyQualifiedDomainName", fqdn),
            item("OSName", os_name),
            item("OSVersion", "10.0.20348"),
        ],
    }


def _vm(name, vm_id, state, cpu, mem_gib, adapters, disks, clustered=True, uptime=0) -> dict:
    return {
        "Name": name,
        "Id": vm_id,
        "State": state,
        "ProcessorCount": cpu,
        "MemoryAssigned": mem_gib * GiB if state == "Running" else 0,
        "MemoryStartup": mem_gib * GiB,
        "DynamicMemoryEnabled": False,
        "Generation": 2,
        "Version": "10.0",
        "Uptime": {"TotalSeconds": uptime},
        "IntegrationServicesState": "Up to date" if state == "Running" else "",
        "IsClustered": clustered,
        "Path": f"C:\\ClusterStorage\\Volume1\\{name}",
        "_adapters": adapters,
        "_disks": disks,
    }


def _adapter(mac, switch, ips=(), mode="Untagged", vlan=0, allowed="") -> dict:
    return {
        "Name": "Network Adapter",
        "MacAddress": mac,
        "SwitchName": switch,
        "Connected": True,
        "IPAddresses": list(ips),
        "_vlan": {"OperationMode": mode, "AccessVlanId": vlan, "AllowedVlanIdListString": allowed},
    }


def _disk_drive(path, location=0, number=None) -> dict:
    return {
        "Path": path,
        "ControllerType": "SCSI",
        "ControllerNumber": 0,
        "ControllerLocation": location,
        "DiskNumber": number,
    }


CSV_NAA = "600A098038304437522B4F6A5A6B7A31"
CLUSTER = {
    "Name": "HVCLU01",
    "Domain": "lab.local",
    "_networks": [
        {"Name": "Management", "Role": "ClusterAndClient"},
        {"Name": "Heartbeat", "Role": "Cluster"},
    ],
    "_nodes": [
        {"Name": "HV01", "State": "Up"},
        {"Name": "HV02", "State": "Up"},
        {"Name": "HV03", "State": "Down"},
    ],
    "_interfaces": [
        {"Node": "HV01", "Network": "Heartbeat", "Address": "10.99.0.1"},
        {"Node": "HV01", "Network": "Management", "Address": "127.0.0.1"},
        {"Node": "HV02", "Network": "Heartbeat", "Address": "10.99.0.2"},
        {"Node": "HV02", "Network": "Management", "Address": "127.0.0.2"},
        {"Node": "HV03", "Network": "Management", "Address": "10.20.0.13"},
    ],
    "_csvs": [
        {
            "Name": "Cluster Disk 1",
            "State": "Online",
            "OwnerNode": "HV01",
            "SharedVolumeInfo": {
                "FriendlyVolumeName": "C:\\ClusterStorage\\Volume1",
                "Partition": {"Size": 2048 * GiB, "FreeSpace": 1500 * GiB},
            },
        }
    ],
}


def _cim(serial, uuid_, domain="lab.local", memory=512) -> dict:
    return {
        "Win32_ComputerSystem": {
            "Domain": domain,
            "Manufacturer": "Dell Inc.",
            "Model": "PowerEdge R750",
            "TotalPhysicalMemory": memory * GiB,
        },
        "Win32_BIOS": {"SerialNumber": serial},
        "Win32_ComputerSystemProduct": {"UUID": uuid_},
        "Win32_OperatingSystem": {
            "Caption": "Microsoft Windows Server 2022 Datacenter",
            "Version": "10.0.20348",
            "LastBootUpTime": "2026-11-30T06:00:00Z",
        },
        "Win32_Processor": [
            {
                "Name": "Intel(R) Xeon(R) Gold 6338 CPU @ 2.00GHz",
                "NumberOfCores": 32,
                "NumberOfLogicalProcessors": 64,
                "MaxClockSpeed": 2000,
            }
        ]
        * 2,
    }


def _common_disks(local_paths: list[str]) -> list[dict]:
    return [
        {
            "Number": 0,
            "UniqueId": "6F4EE080041F4F002B6E7E7A0C2A1B3D",
            "SerialNumber": "0062b6e7",
            "BusType": "RAID",
            "FriendlyName": "DELL PERC H755",
            "Size": 960 * GiB,
            "_partitions": [{"AccessPaths": [p, "\\\\?\\Volume{0000}\\"]} for p in local_paths],
        },
        {
            "Number": 1,
            "UniqueId": CSV_NAA,
            "SerialNumber": "804D7R+OjZkz1",
            "BusType": "Fibre Channel",
            "FriendlyName": "NETAPP LUN C-Mode",
            "Size": 2048 * GiB,
            "_partitions": [{"AccessPaths": ["C:\\ClusterStorage\\Volume1\\"]}],
        },
    ]


def _fc(instance: str, wwpn: str, wwnn: str) -> dict:
    return {
        "ConnectionType": "Fibre Channel",
        "PortAddress": wwpn,
        "NodeAddress": wwnn,
        "InstanceName": instance,
    }


HOSTS: dict[str, dict] = {
    "127.0.0.1": {
        "computer": "HV01",
        "cim": _cim("HVSRV01", "4C4C4544-0001-0001-0001-000000000001"),
        "nics": [
            _nic("SLOT 1 Port 1", "Broadcom NetXtreme E-Series #1", "F4-E9-D4-A1-B2-01", 25),
            _nic("SLOT 1 Port 2", "Broadcom NetXtreme E-Series #2", "F4-E9-D4-A1-B2-02", 25),
            _nic("Embedded NIC 1", "Broadcom 5720 #1", "F4-E9-D4-A1-B2-10", 1),
        ],
        "host_vnics": [
            _vnic("Management", "vSwitch-Prod", "00155D0A1001", 10),
            _vnic("LiveMigration", "vSwitch-Prod", "00155D0A1002", 20),
        ],
        "ips": [
            _ip("vEthernet (Management)", "10.10.0.21"),
            _ip("vEthernet (LiveMigration)", "10.10.20.21"),
            _ip("vEthernet (LiveMigration)", "169.254.10.1"),  # APIPA: left out
        ],
        "teams": [],
        "switches": [
            {
                "Name": "vSwitch-Prod",
                "SwitchType": "External",
                "NetAdapterInterfaceDescriptions": [
                    "Broadcom NetXtreme E-Series #1",
                    "Broadcom NetXtreme E-Series #2",
                ],
            },
            {"Name": "Internal", "SwitchType": "Internal"},
        ],
        "hbas": [
            _fc("QLogic QLE2772 #0", "2100F4E9D4A1B201", "2000F4E9D4A1B201"),
            _fc("QLogic QLE2772 #1", "2100F4E9D4A1B202", "2000F4E9D4A1B202"),
        ],
        "disks": _common_disks(["C:\\", "D:\\"]),
        "volumes": [
            {
                "DriveLetter": "C",
                "DriveType": "Fixed",
                "FileSystemLabel": "OS",
                "FileSystemType": "NTFS",
                "Size": 200 * GiB,
                "SizeRemaining": 120 * GiB,
            },
            {
                "DriveLetter": "D",
                "DriveType": "Fixed",
                "FileSystemLabel": "VMs",
                "FileSystemType": "ReFS",
                "Size": 700 * GiB,
                "SizeRemaining": 500 * GiB,
            },
            {
                "DriveLetter": "E",
                "DriveType": "CD-ROM",
                "FileSystemLabel": "",
                "FileSystemType": "",
                "Size": 0,
                "SizeRemaining": 0,
            },
        ],
        "vms": [
            _vm(
                "web01",
                "6f1c2a9e-3b0d-4c55-9e2a-0a1b2c3d4e01",
                "Running",
                4,
                8,
                [
                    _adapter(
                        "00155D0A0001", "vSwitch-Prod", ["10.20.1.11", "fe80::1"], "Access", 120
                    )
                ],
                [_disk_drive("C:\\ClusterStorage\\Volume1\\web01\\web01.vhdx")],
                uptime=86400,
            ),
            _vm(
                "sql01",
                "6f1c2a9e-3b0d-4c55-9e2a-0a1b2c3d4e02",
                "Off",
                8,
                32,
                [_adapter("00155D0A0002", "vSwitch-Prod", [], "Access", 130)],
                [_disk_drive("D:\\VMs\\sql01\\sql01.vhdx"), _disk_drive(None, 1, 3)],
                clustered=False,
            ),
        ],
        "kvp": [
            _kvp("6f1c2a9e-3b0d-4c55-9e2a-0a1b2c3d4e01", "Windows Server 2022", "web01.lab.local")
        ],
        "vhds": [
            {
                "Path": "C:\\ClusterStorage\\Volume1\\web01\\web01.vhdx",
                "Size": 120 * GiB,
                "FileSize": 40 * GiB,
                "VhdType": "Dynamic",
            },
            {
                "Path": "D:\\VMs\\sql01\\sql01.vhdx",
                "Size": 200 * GiB,
                "FileSize": 200 * GiB,
                "VhdType": "Fixed",
            },
        ],
        "cluster": CLUSTER,
    },
    "127.0.0.2": {
        "computer": "HV02",
        "cim": _cim("HVSRV02", "4C4C4544-0001-0001-0001-000000000002"),
        "nics": [
            _nic("SLOT 1 Port 1", "Broadcom NetXtreme E-Series #1", "F4-E9-D4-A1-B3-01", 25),
            _nic(
                "SLOT 1 Port 2",
                "Broadcom NetXtreme E-Series #2",
                "F4-E9-D4-A1-B3-02",
                25,
                "Disconnected",
            ),
            # Used on its own for iSCSI, tagged in the driver.
            _nic("SLOT 2 Port 1", "Intel(R) Ethernet E810 #1", "F4-E9-D4-A1-B3-21", 25, vlan="30"),
        ],
        "host_vnics": [_vnic("Management", "vSwitch-Prod", "00155D0A2001", 10)],
        "ips": [
            _ip("vEthernet (Management)", "10.10.0.22"),
            _ip("SLOT 2 Port 1", "10.0.2.22"),
        ],
        "iscsi": [
            {
                "InitiatorAddress": "10.0.2.22",
                "TargetAddress": "10.0.2.11",
                "TargetPortNumber": 3260,
            },
            {
                "InitiatorAddress": "10.0.2.22",
                "TargetAddress": "10.0.2.12",
                "TargetPortNumber": 3260,
            },
        ],
        "virtual_nics": [
            {
                "Name": "Team1",
                "InterfaceDescription": "Microsoft Network Adapter Multiplexor Driver",
            }
        ],
        "teams": [
            {
                "Name": "Team1",
                "_members": [
                    {"InterfaceDescription": "Broadcom NetXtreme E-Series #1"},
                    {"InterfaceDescription": "Broadcom NetXtreme E-Series #2"},
                ],
            }
        ],
        "switches": [
            {
                "Name": "vSwitch-Prod",
                "SwitchType": "External",
                "NetAdapterInterfaceDescription": "Microsoft Network Adapter Multiplexor Driver",
            }
        ],
        "hbas": [
            _fc("Emulex LPe35002 #0", "100000109B1C2D01", "200000109B1C2D01"),
            {
                "ConnectionType": "iSCSI",
                "PortAddress": "ISCSI ANY PORT",
                "NodeAddress": "iqn.1991-05.com.microsoft:hv02.lab.local",
                "InstanceName": "ROOT\\ISCSIPRT\\0000_0",
            },
        ],
        "disks": _common_disks(["C:\\"]),
        "volumes": [
            {
                "DriveLetter": "C",
                "DriveType": "Fixed",
                "FileSystemLabel": "",
                "FileSystemType": "NTFS",
                "Size": 200 * GiB,
                "SizeRemaining": 150 * GiB,
            },
        ],
        "vms": [
            _vm(
                "app01",
                "6f1c2a9e-3b0d-4c55-9e2a-0a1b2c3d4e03",
                "Saved",
                2,
                4,
                [_adapter("00155D0A0003", "vSwitch-Prod", [], "Trunk", 0, "100-110,120")],
                [_disk_drive("\\\\fs01.lab.local\\vms\\app01\\app01.vhdx")],
            ),
            _vm(
                "dc01",
                "6f1c2a9e-3b0d-4c55-9e2a-0a1b2c3d4e04",
                "Running",
                2,
                4,
                [_adapter("00155D0A0004", "vSwitch-Prod", ["10.20.1.5"])],
                [_disk_drive("C:\\ClusterStorage\\Volume1\\dc01\\dc01.avhdx")],
                clustered=False,
                uptime=3600,
            ),
        ],
        "kvp": [
            _kvp("6f1c2a9e-3b0d-4c55-9e2a-0a1b2c3d4e04", "Windows Server 2022", "dc01.lab.local")
        ],
        "vhds": [
            {
                "Path": "\\\\fs01.lab.local\\vms\\app01\\app01.vhdx",
                "Size": 60 * GiB,
                "FileSize": 12 * GiB,
                "VhdType": "Dynamic",
            },
            {
                "Path": "C:\\ClusterStorage\\Volume1\\dc01\\dc01.avhdx",
                "Size": 80 * GiB,
                "FileSize": 2 * GiB,
                "VhdType": "Differencing",
            },
        ],
        "cluster": CLUSTER,
    },
    "127.0.0.3": {
        "computer": "HV10",
        "cim": _cim(
            "HVSRV10", "4C4C4544-0001-0001-0001-000000000010", domain="WORKGROUP", memory=128
        ),
        "nics": [
            _nic("Ethernet 1", "Intel(R) Ethernet Controller X710 #1", "3C-FD-FE-00-00-01", 10)
        ],
        "teams": [],
        "switches": [
            {
                "Name": "External",
                "SwitchType": "External",
                "NetAdapterInterfaceDescriptions": ["Intel(R) Ethernet Controller X710 #1"],
            }
        ],
        "hbas": [],
        "disks": [
            {
                "Number": 0,
                "UniqueId": "{abc}",
                "SerialNumber": "S1",
                "BusType": "NVMe",
                "FriendlyName": "Samsung PM9A3",
                "Size": 1920 * GiB,
                "_partitions": [{"AccessPaths": ["C:\\"]}],
            },
        ],
        "volumes": [
            {
                "DriveLetter": "C",
                "DriveType": "Fixed",
                "FileSystemLabel": "",
                "FileSystemType": "NTFS",
                "Size": 1900 * GiB,
                "SizeRemaining": 1000 * GiB,
            },
        ],
        "vms": [
            _vm(
                "lab01",
                "6f1c2a9e-3b0d-4c55-9e2a-0a1b2c3d4e10",
                "Paused",
                1,
                2,
                [],
                [_disk_drive("C:\\Hyper-V\\lab01.vhdx")],
                clustered=False,
            ),
        ],
        "kvp": [],
        "vhds": [
            {
                "Path": "C:\\Hyper-V\\lab01.vhdx",
                "Size": 40 * GiB,
                "FileSize": 10 * GiB,
                "VhdType": "Dynamic",
            }
        ],
        "cluster": None,
    },
    "127.0.0.4": {"computer": "WS01", "no_hyperv": True},
}

# PowerShell functions that stand in for the Hyper-V, storage, networking, CIM and failover
# clustering cmdlets; they answer from $D, the host's inventory above.
MOCKS = r"""
$env:COMPUTERNAME = $D.computer
function Get-CimInstance { param([Parameter(Position = 0)]$ClassName, $Namespace)
    if ($ClassName -eq 'Msvm_KvpExchangeComponent') { return $D.kvp }
    $D.cim.$ClassName }
function Get-NetAdapter { param([switch]$Physical, $Name)
    $all = @($D.nics) + @($D.virtual_nics | Where-Object { $_ })
    if ($Name) { $hit = $all | Where-Object Name -eq $Name
        if (-not $hit) { throw "No MSFT_NetAdapter objects found with Name '$Name'" }
        return $hit }
    $D.nics }
function Get-NetLbfoTeam { $D.teams }
function Get-NetLbfoTeamMember { param($Team) ($D.teams | Where-Object Name -eq $Team)._members }
function Get-InitiatorPort { $D.hbas }
function Get-Disk { $D.disks }
function Get-Partition { param($DiskNumber)
    ($D.disks | Where-Object Number -eq $DiskNumber)._partitions }
function Get-Volume { $D.volumes }
function Get-VMSwitch { $D.switches }
function Get-VMNetworkAdapter { param($VM, [switch]$ManagementOS)
    if ($ManagementOS) { return $D.host_vnics }
    $VM._adapters }
function Get-VMNetworkAdapterVlan {
    param($VMNetworkAdapter, [switch]$ManagementOS, $VMNetworkAdapterName)
    if ($ManagementOS) {
        return ($D.host_vnics | Where-Object Name -eq $VMNetworkAdapterName)._vlan }
    $VMNetworkAdapter._vlan }
function Get-NetAdapterAdvancedProperty { param($Name, $RegistryKeyword)
    $nic = $D.nics | Where-Object Name -eq $Name
    if (-not $nic._vlan) { throw "No matching keyword value found. Keyword = $RegistryKeyword" }
    [pscustomobject]@{ RegistryKeyword = 'VlanID'; RegistryValue = @($nic._vlan) } }
function Get-NetIPAddress { param($InterfaceAlias, $AddressFamily)
    @($D.ips | Where-Object InterfaceAlias -eq $InterfaceAlias) }
function Get-IscsiConnection { $D.iscsi }
function Get-VMHardDiskDrive { param($VM) $VM._disks }
function Get-VHD { param($Path)
    $hit = $D.vhds | Where-Object Path -eq $Path
    if (-not $hit) { throw "The system cannot find the file specified: $Path" }
    $hit }
if (-not $D.no_hyperv) { function Get-VM { $D.vms } }
if ($D.cluster) {
    function Get-Cluster { $D.cluster }
    function Get-ClusterNetwork { $D.cluster._networks }
    function Get-ClusterNode { $D.cluster._nodes }
    function Get-ClusterNetworkInterface { param($Node)
        $D.cluster._interfaces | Where-Object Node -eq $Node }
    function Get-ClusterSharedVolume { $D.cluster._csvs }
}
"""


def prelude(address: str) -> str:
    data = json.dumps(HOSTS[address])
    return f"$D = @'\n{data}\n'@ | ConvertFrom-Json\n{MOCKS}\n"


# --- WS-Management ----------------------------------------------------------------------


@dataclass
class Command:
    argv: list[str]
    stdin: bytes = b""
    done: bool = False
    stdout: bytes = b""
    stderr: bytes = b""
    code: int = 0
    sent: bool = False


@dataclass
class State:
    shells: dict[str, dict[str, Command]]
    ran: list[tuple[str, list[str]]]  # (address, command line) of every command run


def envelope(action: str, relates_to: str, body: str) -> str:
    return (
        f'<s:Envelope xmlns:s="{NS["s"]}" xmlns:a="{NS["a"]}" xmlns:w="{NS["w"]}" '
        f'xmlns:rsp="{NS["rsp"]}" xmlns:x="{TRANSFER}">'
        f"<s:Header><a:Action>{action}</a:Action>"
        f"<a:MessageID>uuid:{uuid.uuid4()}</a:MessageID>"
        f"<a:RelatesTo>{relates_to}</a:RelatesTo></s:Header>"
        f"<s:Body>{body}</s:Body></s:Envelope>"
    )


def fault(relates_to: str, reason: str) -> str:
    return envelope(
        "http://schemas.dmtf.org/wbem/wsman/1/wsman/fault",
        relates_to,
        "<s:Fault><s:Code><s:Value>s:Receiver</s:Value></s:Code>"
        f'<s:Reason><s:Text xml:lang="en-US">{reason}</s:Text></s:Reason></s:Fault>',
    )


def run_pwsh(address: str, command: Command) -> None:
    argv = list(command.argv)
    if not argv or argv[0].lower() != "powershell.exe":
        command.code, command.stderr = 1, b"only powershell.exe is simulated"
        return
    stdin = command.stdin
    if b"dcm-hyperv-inventory" in stdin:
        stdin = prelude(address).encode() + stdin
    argv = [pwsh() or "pwsh"] + [a for a in argv[1:]]
    if "-ExecutionPolicy" in argv:  # not supported by pwsh on Linux
        i = argv.index("-ExecutionPolicy")
        del argv[i : i + 2]
    proc = subprocess.run(argv, input=stdin, capture_output=True, timeout=120)
    command.stdout, command.stderr, command.code = proc.stdout, proc.stderr, proc.returncode


def handle(state: State, address: str, body: bytes) -> tuple[int, str]:
    root = ET.fromstring(body)
    action = root.findtext("s:Header/a:Action", "", NS)
    message_id = root.findtext("s:Header/a:MessageID", "", NS)
    selector = root.find("s:Header/w:SelectorSet/w:Selector[@Name='ShellId']", NS)
    shell_id = selector.text if selector is not None else None
    payload = root.find("s:Body", NS)
    name = action.rsplit("/", 1)[-1]

    if action == f"{TRANSFER}/Create":
        shell_id = str(uuid.uuid4()).upper()
        state.shells[shell_id] = {}
        return 200, envelope(
            f"{TRANSFER}/CreateResponse",
            message_id,
            "<x:ResourceCreated><a:Address>https://localhost/wsman</a:Address>"
            f"<a:ReferenceParameters><w:ResourceURI>{SHELL_URI}/cmd</w:ResourceURI>"
            f'<w:SelectorSet><w:Selector Name="ShellId">{shell_id}</w:Selector></w:SelectorSet>'
            f"</a:ReferenceParameters></x:ResourceCreated>"
            f"<rsp:Shell><rsp:ShellId>{shell_id}</rsp:ShellId></rsp:Shell>",
        )
    if shell_id not in state.shells:
        return 500, fault(message_id, "The request for the Windows Remote Shell is not valid.")
    commands = state.shells[shell_id]
    if action == f"{TRANSFER}/Delete":
        del state.shells[shell_id]
        return 200, envelope(f"{TRANSFER}/DeleteResponse", message_id, "")
    if name == "Command":
        line = payload.find("rsp:CommandLine", NS)
        argv = [line.findtext("rsp:Command", "", NS).strip('"')]
        # pywinrm sends the arguments as one string, as Windows would get a command line.
        for arg in line.findall("rsp:Arguments", NS):
            argv += (arg.text or "").split()
        command_id = str(uuid.uuid4()).upper()
        commands[command_id] = Command(argv)
        state.ran.append((address, argv))
        return 200, envelope(
            f"{SHELL_URI}/CommandResponse",
            message_id,
            f"<rsp:CommandResponse><rsp:CommandId>{command_id}</rsp:CommandId>"
            "</rsp:CommandResponse>",
        )
    if name == "Send":
        for stream in payload.findall("rsp:Send/rsp:Stream", NS):
            command = commands[stream.get("CommandId")]
            command.stdin += base64.b64decode(stream.text or "")
        return 200, envelope(f"{SHELL_URI}/SendResponse", message_id, "<rsp:SendResponse/>")
    if name == "Receive":
        command_id = payload.find("rsp:Receive/rsp:DesiredStream", NS).get("CommandId")
        command = commands[command_id]
        if not command.done:
            run_pwsh(address, command)
            command.done = True
        streams = ""
        if not command.sent:
            for stream, data in (("stdout", command.stdout), ("stderr", command.stderr)):
                for i in range(0, len(data), 8192):
                    chunk = base64.b64encode(data[i : i + 8192]).decode()
                    streams += (
                        f'<rsp:Stream Name="{stream}" CommandId="{command_id}">{chunk}</rsp:Stream>'
                    )
            command.sent = True
        return 200, envelope(
            f"{SHELL_URI}/ReceiveResponse",
            message_id,
            f"<rsp:ReceiveResponse>{streams}"
            f'<rsp:CommandState CommandId="{command_id}" '
            f'State="{SHELL_URI}/CommandState/Done">'
            f"<rsp:ExitCode>{command.code}</rsp:ExitCode></rsp:CommandState>"
            "</rsp:ReceiveResponse>",
        )
    if name == "Signal":
        command_id = payload.find("rsp:Signal", NS).get("CommandId")
        commands.pop(command_id, None)
        return 200, envelope(f"{SHELL_URI}/SignalResponse", message_id, "<rsp:SignalResponse/>")
    return 500, fault(message_id, f"unsupported action {action}")


def create_app(state: State, default: str | None = None):
    import spnego
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.routing import Route

    # NTLM authenticates a connection; its context lives as long as the connection.
    contexts: dict[tuple, object] = {}
    authenticated: set[tuple] = set()

    async def wsman(request: Request) -> Response:
        conn = (request.client.host, request.client.port, request.url.hostname)
        address = request.url.hostname or ""
        if address not in HOSTS:
            if default is None:
                return Response(status_code=404)
            address = default
        header = request.headers.get("authorization", "")
        body = await request.body()
        if header:
            scheme, _, token = header.partition(" ")
            if scheme.lower() not in ("ntlm", "negotiate"):
                return Response(status_code=401, headers={"WWW-Authenticate": "Negotiate"})
            raw = base64.b64decode(token)
            if raw[8:12] == b"\x01\x00\x00\x00" or conn not in contexts:
                contexts[conn] = spnego.server(protocol="ntlm")
                authenticated.discard(conn)
            ctx = contexts[conn]
            try:
                out = ctx.step(raw)
            except Exception:
                contexts.pop(conn, None)
                return Response(status_code=401)
            if not ctx.complete:
                challenge = f"{scheme} {base64.b64encode(out).decode()}"
                return Response(status_code=401, headers={"WWW-Authenticate": challenge})
            authenticated.add(conn)
        if conn not in authenticated:
            return Response(status_code=401, headers={"WWW-Authenticate": "Negotiate, NTLM"})
        if not body:
            return Response(status_code=200)
        if HOSTS[address].get("refuse"):
            return Response(status_code=503)
        status, text = handle(state, address, body)
        return Response(text, status_code=status, media_type="application/soap+xml;charset=UTF-8")

    return Starlette(routes=[Route("/wsman", wsman, methods=["POST"])])


def serve(port: int, cert_dir: Path, addresses=ADDRESSES, default: str | None = None) -> None:
    import asyncio

    import uvicorn

    from tests.ontapsim import self_signed

    key, cert = self_signed(cert_dir)
    users = cert_dir / "ntlm-users"
    users.write_text(f"{DOMAIN}:{USERNAME}:{PASSWORD}\n")
    os.environ["NTLM_USER_FILE"] = str(users)
    sockets = []
    for address in addresses:
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((address, port))
        sockets.append(s)
    state = State(shells={}, ran=[])
    config = uvicorn.Config(
        create_app(state, default),
        log_level="warning",
        ssl_keyfile=str(key),
        ssl_certfile=str(cert),
        timeout_keep_alive=30,
    )
    asyncio.run(uvicorn.Server(config).serve(sockets=sockets))


# --- running it ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Running:
    process: subprocess.Popen
    port: int
    folder: tempfile.TemporaryDirectory

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.folder.cleanup()


def start(port: int | None = None) -> Running:
    port = port or _free_port()
    folder = tempfile.TemporaryDirectory()
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.winrmsim", "--port", str(port), "--dir", folder.name],
        cwd=Path(__file__).resolve().parents[1],
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"winrmsim exited with {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.2", port), timeout=0.5):
                return Running(process, port, folder)
        except OSError:
            time.sleep(0.1)
    process.kill()
    raise RuntimeError("winrmsim did not start")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--port", type=int, default=5986)
    parser.add_argument("--dir", help="folder for the certificate (default: a new one)")
    parser.add_argument(
        "--host",
        help="also listen on this address (e.g. 0.0.0.0, for containers); a request to an "
        "address of no simulated host gets the host given with --default",
    )
    parser.add_argument("--default", default="127.0.0.3", choices=ADDRESSES)
    args = parser.parse_args()
    folder = Path(args.dir) if args.dir else Path(tempfile.mkdtemp(prefix="winrmsim-"))
    if args.host:
        print(f"WinRM simulator on {args.host} port {args.port}: {HOSTS[args.default]['computer']}")
        serve(args.port, folder, (args.host,), args.default)
        return
    print(
        f"WinRM simulator on {', '.join(ADDRESSES)} port {args.port} (user {DOMAIN}\\{USERNAME})",
        flush=True,
    )
    serve(args.port, folder)


if __name__ == "__main__":
    main()
