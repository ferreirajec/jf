"""Simulators of the two HPE storage APIs, read only, over HTTPS.

- ``nimble``: the NimbleOS REST API (HPE Alletra 5000/6000, Nimble). Group "nimble-grp01" of
  one Alletra 6030 (controllers A and B, one expansion shelf), pool "default", four
  volumes (one offline), iSCSI on subnet "iscsi-a" (VLAN 30) and two FC ports per
  controller. Every list is paged (``startRow`` / ``endRow`` / ``totalRows``). The
  software update actions (download, precheck, start) move on one read at a time.
- ``wsapi``: the Web Services API of HPE Alletra Storage MP B10000 / Alletra 9000 /
  Primera / 3PAR. System "alletra-mp01", model "HPE Alletra Storage MP B10240", two nodes
  (node 1 offline when ``state.node_down``), CPGs SSD_r6 and SSD_r1, volumes with their
  snapshots and the array's own .srdata / admin, VLUN exports, and FC + iSCSI host ports.

    python -m tests.hpesim nimble --port 5392
    python -m tests.hpesim wsapi --port 8443

Field names as in HPE's SDKs (nimble-sdk, python-3parclient).
"""

from __future__ import annotations

import argparse
import asyncio
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tests.ontapsim import self_signed

USERNAME = "dcm-monitor"
PASSWORD = "hpe-array-pass-7781"
GiB = 1024**3
MiB = 1024**2

# --- NimbleOS -------------------------------------------------------------------------------

NIMBLE_VERSION = "6.1.2.200-1035784-opt"
NIMBLE_NEXT = "6.1.2.300-1045123-opt"  # offered by InfoSight; the update job goes to it
NIMBLE_BLOCKED = "6.2.0.0-1060113-opt"
NIMBLE_SERIALS = {
    # volume name -> serial number (a host sees eui.<serial>)
    "vmfs-prod01": "6f4c0e2b9a1d7e3a6c9ce900a1b2c3d4",
    "vmfs-prod02": "6f4c0e2b9a1d7e3a6c9ce900a1b2c3d5",
    "csv-hyperv01": "6f4c0e2b9a1d7e3a6c9ce900a1b2c3d6",
    "old-archive": "6f4c0e2b9a1d7e3a6c9ce900a1b2c3d7",
}


def _nimble_volume(id_, name, size_gib, used_gib, groups, online=True):
    return {
        "id": f"06{id_:040x}",
        "name": name,
        "size": size_gib * 1024,  # MiB
        "pool_name": "default",
        "online": online,
        "vol_state": "online" if online else "offline",
        "serial_number": NIMBLE_SERIALS[name],
        "total_usage_bytes": used_gib * GiB,
        "num_snaps": 0,
        "access_control_records": [{"initiator_group_name": g} for g in groups],
    }


def nimble_data(node_down: bool = False) -> dict[str, list[dict]]:
    return {
        "groups": [
            {
                "id": "0028b1c2d3e4f5a6b7000000000000000000000001",
                "name": "nimble-grp01",
                "version_current": NIMBLE_VERSION,
                "iscsi_enabled": True,
                "fc_enabled": True,
            }
        ],
        "arrays": [
            {
                "id": "0928b1c2d3e4f5a6b7000000000000000000000001",
                "name": "nimble-a01",
                "model": "6030",
                "extended_model": "AF6030-4P-46T",
                "serial": "AF-208417",
                "version": NIMBLE_VERSION,
                "role": "leader",
            }
        ],
        "controllers": [
            {
                "name": "A",
                "array_name": "nimble-a01",
                "serial": "AC-208417-C1",
                "model": "6030",
                "state": "active",
                "power_status": "ok",
                "fan_status": "ok",
                "temperature_status": "ok",
            },
            {
                "name": "B",
                "array_name": "nimble-a01",
                "serial": "AC-208417-C2",
                "model": "6030",
                "state": "standby",
                "power_status": "failed" if node_down else "ok",
                "fan_status": "ok",
                "temperature_status": "ok",
            },
        ],
        "shelves": [
            {
                "array_name": "nimble-a01",
                "serial": "AF-208417-ES1",
                "model": "ES3",
                "model_ext": "ES3-24D-46T",
                "psu_overall_status": "ok",
                "fan_overall_status": "degraded",
                "temp_overall_status": "ok",
            }
        ],
        "pools": [
            {
                "id": "0a28b1c2d3e4f5a6b7000000000000000000000001",
                "name": "default",
                "capacity": 46 * 1024 * GiB,
                "usage": 12 * 1024 * GiB,
                "free_space": 34 * 1024 * GiB,
                "array_list": [{"arrayname": "nimble-a01"}],
            }
        ],
        "volumes": [
            _nimble_volume(1, "vmfs-prod01", 4096, 2900, ["esx-cluster"]),
            _nimble_volume(2, "vmfs-prod02", 2048, 512, ["esx-cluster"]),
            _nimble_volume(3, "csv-hyperv01", 1024, 300, ["hv-cluster", "hv-backup"]),
            _nimble_volume(4, "old-archive", 512, 10, [], online=False),
        ],
        "subnets": [
            {
                "name": "mgmt",
                "network": "10.10.0.0",
                "netmask": "255.255.255.0",
                "type": "mgmt",
                "allow_iscsi": False,
            },
            {
                "name": "iscsi-a",
                "network": "10.0.2.0",
                "netmask": "255.255.255.0",
                "type": "data",
                "allow_iscsi": True,
                "discovery_ip": "10.0.2.50",
                "vlan_id": 30,
            },
        ],
        "network_interfaces": [
            {
                "array_name_or_serial": "nimble-a01",
                "controller_name": ctrl,
                "name": port,
                "mac": f"00:0c:29:aa:0{n}:0{i}",
                "link_status": "up",
                "ip_list": [{"ip": ip}],
            }
            for n, ctrl in enumerate("AB")
            for i, (port, ip) in enumerate(
                (("eth1", f"10.10.0.{61 + n}"), ("tg1a", f"10.0.2.{51 + n}"))
            )
        ],
        "fibre_channel_interfaces": [
            {
                "array_name_or_serial": "nimble-a01",
                "controller_name": ctrl,
                "name": f"fc{p}",
                "wwpn": f"56:c9:ce:90:4e:b2:0{n}:0{p}",
                "wwnn": "56:c9:ce:90:4e:b2:00:00",
                "online": True,
                "link_info": {"link_status": "up"},
            }
            for n, ctrl in enumerate("AB")
            for p in (1, 2)
        ],
        "alarms": [
            {
                "id": "2a28b1c2d3e4f5a6b7000000000000000000000001",
                "array": "nimble-a01",
                "object_name": "nimble-a01",
                "severity": "warning",
                "status": "open",
                "type": "shelf_fan_degraded",
                "activity": "Fan 2 of shelf AF-208417-ES1 is degraded",
            },
            {
                "id": "2a28b1c2d3e4f5a6b7000000000000000000000002",
                "array": "nimble-a01",
                "object_name": "vmfs-prod01",
                "severity": "critical",
                "status": "acknowledged",
                "type": "vol_space_low",
                "activity": "Volume vmfs-prod01 was low on space",
            },
        ],
        # the FC host of group hv-backup, logged in through a port of each controller
        "fibre_channel_sessions": [
            {
                "id": f"2b28b1c2d3e4f5a6b70000000000000000000000{n:02d}",
                "initiator_info": {"wwpn": "10:00:00:90:fa:1b:2c:3d"},
                "target_info": {"wwpn": f"56:c9:ce:90:4e:b2:0{n}:01"},
            }
            for n in (0, 1)
        ],
    }


# --- WSAPI ----------------------------------------------------------------------------------

WSAPI_VERSION = "10.4.2"
WWNS = {
    "vv-esx-prod01": "60002AC0000000000000001A0002A0B1",
    "vv-esx-prod02": "60002AC0000000000000001B0002A0B1",
    "vv-sql01": "60002AC0000000000000001C0002A0B1",
}


def _wsapi_volume(id_, name, cpg, size_gib, used_gib, copy_type=1, parent=None):
    return {
        "id": id_,
        "name": name,
        "uuid": f"1b0f7c3e-0000-4000-8000-{id_:012d}",
        "wwn": WWNS.get(name, f"60002AC00000000000000{id_:03X}0002A0B1"),
        "sizeMiB": size_gib * 1024,
        "userCPG": cpg,
        "copyType": copy_type,
        "copyOf": parent,
        "state": 1,
        "provisioningType": 6,
        "userSpace": {"usedMiB": used_gib * 1024},
    }


def wsapi_data(node_down: bool = False) -> dict:
    return {
        "system": {
            "id": 410071,
            "name": "alletra-mp01",
            "model": "HPE Alletra Storage MP B10240",
            "serialNumber": "CZ24050R7K",
            "systemVersion": WSAPI_VERSION,
            "totalNodes": 2,
            "clusterNodes": [0, 1],
            "onlineNodes": [0] if node_down else [0, 1],
            "masterNode": 0,
        },
        "capacity": {"allCapacity": {"totalMiB": 80 * 1024 * 1024, "freeMiB": 50 * 1024 * 1024}},
        "cpgs": [
            {
                "id": 0,
                "uuid": "c0a1b2c3-0000-4000-8000-000000000000",
                "name": "SSD_r6",
                "state": 1,
                "UsrUsage": {"usedMiB": 20 * 1024 * 1024},
                "SAUsage": {"usedMiB": 512},
                "SDUsage": {"usedMiB": 1024 * 1024},
            },
            {
                "id": 1,
                "uuid": "c0a1b2c3-0000-4000-8000-000000000001",
                "name": "SSD_r1",
                "state": 2,
                "UsrUsage": {"usedMiB": 2 * 1024 * 1024},
                "SAUsage": {"usedMiB": 0},
                "SDUsage": {"usedMiB": 0},
            },
        ],
        "volumes": [
            _wsapi_volume(0, "admin", "SSD_r6", 10, 10),
            _wsapi_volume(1, ".srdata", "SSD_r6", 60, 40),
            _wsapi_volume(10, "vv-esx-prod01", "SSD_r6", 8192, 6000),
            _wsapi_volume(11, "vv-esx-prod02", "SSD_r6", 4096, 1024),
            _wsapi_volume(12, "vv-sql01", "SSD_r1", 2048, 1500),
            _wsapi_volume(13, "vv-sql01.snap1", "SSD_r1", 2048, 0, copy_type=3, parent="vv-sql01"),
        ],
        "vluns": [
            {"lun": 1, "volumeName": "vv-esx-prod01", "hostname": "esx01", "active": True},
            {"lun": 1, "volumeName": "vv-esx-prod01", "hostname": "esx02", "active": True},
            {"lun": 2, "volumeName": "vv-esx-prod02", "hostname": "esx01", "active": True},
            {"lun": 3, "volumeName": "vv-sql01", "hostname": "sql-host", "active": True},
        ],
        "ports": [
            # FC host ports, one per node and slot
            *(
                {
                    "portPos": {"node": n, "slot": 2, "cardPort": p},
                    "mode": 2,
                    "type": 1,
                    "protocol": 1,
                    "linkState": 4 if not (node_down and n == 1) else 5,
                    "portWWN": f"21{n}{p}0002AC02A0B1",
                    "label": f"FC-N{n}S2P{p}",
                }
                for n in (0, 1)
                for p in (1, 2)
            ),
            # iSCSI host ports
            *(
                {
                    "portPos": {"node": n, "slot": 3, "cardPort": 1},
                    "mode": 2,
                    "type": 8,
                    "protocol": 2,
                    "linkState": 4,
                    "IPAddr": f"10.0.2.6{n}",
                }
                for n in (0, 1)
            ),
            # an unconfigured iSCSI port, a disk port and an RCIP port: left out
            {
                "portPos": {"node": 1, "slot": 3, "cardPort": 2},
                "mode": 2,
                "type": 8,
                "protocol": 2,
                "linkState": 10,
                "IPAddr": "0.0.0.0",
            },
            {
                "portPos": {"node": 0, "slot": 0, "cardPort": 1},
                "mode": 3,
                "type": 2,
                "protocol": 5,
                "linkState": 4,
            },
            {
                "portPos": {"node": 0, "slot": 0, "cardPort": 2},
                "mode": 4,
                "type": 7,
                "protocol": 4,
                "linkState": 4,
                "IPAddr": "192.168.250.1",
            },
        ],
    }


# --- the servers ----------------------------------------------------------------------------


NIMBLE_GROUPS = {
    # initiator group -> (protocol, initiators)
    "esx-cluster": ("iscsi", ["iqn.1998-01.com.vmware:esx01", "iqn.1998-01.com.vmware:esx02"]),
    "hv-cluster": ("iscsi", ["iqn.1991-05.com.microsoft:hv01.lab.local"]),
    "hv-backup": ("fc", ["10:00:00:90:fa:1b:2c:3d"]),
}
WSAPI_HOSTS = {
    "esx01": (["iqn.1998-01.com.vmware:esx01"], ["2100F4E9D4A1B2C3"]),
    "esx02": (["iqn.1998-01.com.vmware:esx02"], []),
    "sql-host": ([], ["10000090FA1B2C3D"]),
}
# initiator -> the host ports (node:slot:port) it is logged in through
WSAPI_LOGINS = {
    "iqn.1998-01.com.vmware:esx01": [
        {"node": 0, "slot": 3, "cardPort": 1},
        {"node": 1, "slot": 3, "cardPort": 1},
    ],
    "2100F4E9D4A1B2C3": [
        {"node": 0, "slot": 2, "cardPort": 1},
        {"node": 1, "slot": 2, "cardPort": 1},
    ],
    "iqn.1998-01.com.vmware:esx02": [{"node": 0, "slot": 3, "cardPort": 1}],
    "10000090FA1B2C3D": [
        {"node": 0, "slot": 2, "cardPort": 2},
        {"node": 1, "slot": 2, "cardPort": 2},
    ],
}
NIMBLE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:-]{0,214}$")
WSAPI_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,31}$")


def _nimble_state() -> dict[str, list[dict]]:
    data = nimble_data()
    groups = []
    for n, (name, (protocol, initiators)) in enumerate(NIMBLE_GROUPS.items(), 1):
        group = {"id": f"02{n:040x}", "name": name, "access_protocol": protocol}
        key = "fc_initiators" if protocol == "fc" else "iscsi_initiators"
        field = "wwpn" if protocol == "fc" else "iqn"
        group[key] = [{field: i} for i in initiators]
        groups.append(group)
    by_name = {g["name"]: g for g in groups}
    acrs = []
    for v in data["volumes"]:
        for record in v.pop("access_control_records"):
            g = by_name[record["initiator_group_name"]]
            acrs.append(
                {
                    "id": f"0d{len(acrs) + 1:040x}",
                    "vol_id": v["id"],
                    "vol_name": v["name"],
                    "initiator_group_id": g["id"],
                    "initiator_group_name": g["name"],
                }
            )
    data["initiator_groups"] = groups
    data["access_control_records"] = acrs
    data["software_versions"] = [
        {"version": NIMBLE_VERSION, "name": "current", "status": "installed"},
        {
            "version": NIMBLE_NEXT,
            "name": "6.1.2.300",
            "status": "available",
            "total_bytes": 2 * GiB,
            "downloaded_bytes": 0,
            "blacklist_reason": "",
            "release_status": "GA",
        },
        {
            "version": NIMBLE_BLOCKED,
            "name": "6.2.0.0",
            "status": "available",
            "total_bytes": 2 * GiB,
            "downloaded_bytes": 0,
            "blacklist_reason": "the group has an unsupported configuration for this release",
            "release_status": "GA",
        },
    ]
    return data


def _wsapi_state() -> dict:
    data = wsapi_data()
    data["hosts"] = [
        {
            "id": n,
            "name": name,
            "iSCSIPaths": [
                {"name": i, "IPAddr": f"10.0.2.{20 + n}", "portPos": WSAPI_LOGINS.get(i)}
                for i in iscsi
            ],
            "FCPaths": [{"wwn": w, "portPos": WSAPI_LOGINS.get(w)} for w in fc],
        }
        for n, (name, (iscsi, fc)) in enumerate(WSAPI_HOSTS.items(), 1)
    ]
    for host in data["hosts"]:
        # one path entry per logged-in port, as "showhost" lists them
        for key in ("iSCSIPaths", "FCPaths"):
            paths = []
            for p in host[key]:
                for pos in p.pop("portPos") or [None]:
                    paths.append({**p, **({"portPos": pos} if pos else {})})
            host[key] = paths
    return data


@dataclass
class State:
    kind: str
    page_size: int = 100
    requests: list[str] = field(default_factory=list)
    sessions: set[str] = field(default_factory=set)
    closed: int = 0
    node_down: bool = False
    deny: set[str] = field(default_factory=set)  # paths answered 403 (a limited role)
    fail: set[str] = field(default_factory=set)  # "METHOD /path" prefixes answered 500
    data: dict = field(default_factory=dict)  # what the array holds; changed by the writes
    counter: int = 100
    # NimbleOS software update: reads of the group / versions before a download or an
    # update completes, and reads during the update answered 503 (the failover).
    download_polls: int = 2
    update_polls: int = 3
    update_blips: int = 1
    update_fails: bool = False

    def __post_init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.requests.clear()
        self.sessions.clear()
        self.closed = 0
        self.node_down = False
        self.deny = set()
        self.fail = set()
        self.data = _nimble_state() if self.kind == "nimble" else _wsapi_state()
        self.counter = 100
        self.download_polls, self.update_polls, self.update_blips = 2, 3, 1
        self.update_fails = False
        self._downloading: dict | None = None
        self._updating: str | None = None

    def next_id(self) -> int:
        self.counter += 1
        return self.counter

    @property
    def writes(self) -> list[str]:
        """The changes asked of the array (not the session logins and logouts)."""
        return [
            r
            for r in self.requests
            if r.split()[0] in ("POST", "PUT", "DELETE")
            and "/v1/tokens" not in r
            and "/api/v1/credentials" not in r
        ]


def _app(state: State, failure: JSONResponse) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def log(request: Request, call_next):
        query = f"?{request.url.query}" if request.url.query else ""
        line = f"{request.method} {request.url.path}"
        state.requests.append(line + query)
        if any(line.startswith(f) for f in state.fail):
            return failure
        return await call_next(request)

    return app


def build_nimble(state: State) -> FastAPI:
    def error(status: int, code: str, text: str) -> JSONResponse:
        return JSONResponse({"messages": [{"code": code, "text": text}]}, status_code=status)

    app = _app(state, error(500, "SM_http_internal_error", "Internal error (simulated)"))
    data = lambda: state.data  # noqa: E731 - replaced on reset

    def authorised(request: Request) -> bool:
        return request.headers.get("x-auth-token") in state.sessions

    def find(obj: str, id_: str) -> dict | None:
        return next((r for r in data()[obj] if r["id"] == id_), None)

    def acrs_of(**match) -> list[dict]:
        return [
            a for a in data()["access_control_records"] if all(a[k] == v for k, v in match.items())
        ]

    def volume_view(v: dict) -> dict:
        records = acrs_of(vol_id=v["id"])
        return {
            **v,
            "access_control_records": [
                {"id": a["id"], "initiator_group_name": a["initiator_group_name"]} for a in records
            ],
        }

    @app.post("/v1/tokens")
    async def login(request: Request):
        body = (await request.json()).get("data") or {}
        if (body.get("username"), body.get("password")) != (USERNAME, PASSWORD):
            return error(401, "SM_http_unauthorized", "Authentication failed")
        token = secrets.token_hex(16)
        state.sessions.add(token)
        return {"data": {"id": "1f" + token[:8], "session_token": token, "username": USERNAME}}

    @app.delete("/v1/tokens/{token_id}")
    async def logout(token_id: str, request: Request):
        state.sessions.discard(request.headers.get("x-auth-token", ""))
        state.closed += 1
        return {"data": {}}

    def advance(obj: str) -> JSONResponse | None:
        """The software download and update moving on, one read at a time."""
        if obj == "software_versions" and state._downloading is not None:
            v = state._downloading
            if state.download_polls > 0:
                state.download_polls -= 1
                v["downloaded_bytes"] = v["total_bytes"] // 2
            else:
                v.update(status="downloaded", downloaded_bytes=v["total_bytes"])
                data()["groups"][0]["update_downloading"] = False
                state._downloading = None
        if obj == "groups" and state._updating is not None:
            group = data()["groups"][0]
            if state.update_blips > 0:
                state.update_blips -= 1
                state.sessions.clear()  # the failover ends the sessions too
                return error(503, "SM_http_service_unavailable", "Group management moving")
            if state.update_polls > 0:
                state.update_polls -= 1
                group["update_progress_msg"] = (
                    f"Updating controller {'B' if state.update_polls >= 2 else 'A'}"
                )
            elif state.update_fails:
                group.update(update_state="failed", update_error_code="SM_ctrlr_not_ready")
                state._updating = None
            else:
                target = state._updating
                group.update(
                    version_current=target, update_state="normal", update_progress_msg=None
                )
                for a in data()["arrays"]:
                    a["version"] = target
                for v in data()["software_versions"]:
                    if v["version"] == target:
                        v["status"] = "installed"
                    elif v["name"] == "current":
                        v["status"] = "available"
                state._updating = None
        return None

    @app.post("/v1/groups/{group_id}/actions/{action}")
    async def group_action(group_id: str, action: str, request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        group = find("groups", group_id)
        if group is None:
            return error(404, "SM_enoent", "Group not found")
        body = (await request.json()).get("data") or {}
        versions = data()["software_versions"]
        if action == "software_download":
            v = next((x for x in versions if x["version"] == body.get("version")), None)
            if v is None:
                return error(400, "SM_invalid_arg_value", f"Unknown version {body.get('version')}")
            if v.get("blacklist_reason"):
                return error(400, "SM_sw_blacklisted", v["blacklist_reason"])
            v.update(status="downloading", downloaded_bytes=0)
            group["update_downloading"] = True
            state._downloading = v
            return {"data": {}}
        if action == "software_cancel_download":
            if state._downloading is not None:
                state._downloading.update(status="available", downloaded_bytes=0)
                state._downloading = None
            group["update_downloading"] = False
            return {"data": {}}
        downloaded = next((x for x in versions if x["status"] == "downloaded"), None)
        if action == "software_update_precheck":
            if downloaded is None:
                return error(400, "SM_sw_not_downloaded", "No software package downloaded")
            return {
                "data": {"version": downloaded["version"]},
                "messages": [{"severity": "info", "text": "All precheck tests passed"}],
            }
        if action == "software_update_start":
            if downloaded is None:
                return error(400, "SM_sw_not_downloaded", "No software package downloaded")
            group.update(
                update_state="in_progress",
                version_target=downloaded["version"],
                update_array_names=[a["name"] for a in data()["arrays"]],
            )
            state._updating = downloaded["version"]
            return {"data": {}}
        return error(400, "SM_invalid_arg_value", f"Unknown action {action}")

    @app.get("/v1/{obj}/detail")
    async def detail(obj: str, request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        if obj in state.deny:
            return error(403, "SM_http_forbidden", "Permission denied")
        if (answer := advance(obj)) is not None:
            return answer
        if obj == "controllers":
            rows = nimble_data(state.node_down)["controllers"]
        elif obj == "volumes":
            rows = [volume_view(v) for v in data()["volumes"]]
        else:
            rows = data().get(obj)
        if rows is None:
            return error(404, "SM_http_not_found", f"Object {obj} not found")
        query = dict(request.query_params)
        start = int(query.pop("startRow", 0))
        end_row = query.pop("endRow", None)
        rows = [r for r in rows if all(str(r.get(k)) == v for k, v in query.items())]
        end = min(int(end_row) if end_row is not None else len(rows), start + state.page_size)
        return {"startRow": start, "endRow": end, "totalRows": len(rows), "data": rows[start:end]}

    @app.post("/v1/volumes")
    async def create_volume(request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        body = (await request.json()).get("data") or {}
        name = body.get("name") or ""
        if not NIMBLE_NAME.match(name):
            return error(400, "SM_invalid_arg_value", f"Invalid value for name: {name}")
        if any(v["name"] == name for v in data()["volumes"]):
            return error(409, "SM_eexist", f"Volume {name} already exists")
        pool = find("pools", body.get("pool_id") or "")
        if pool is None:
            return error(404, "SM_enoent", "Pool not found")
        if not isinstance(body.get("size"), int) or body["size"] <= 0:
            return error(400, "SM_invalid_arg_value", "Invalid value for size")
        n = state.next_id()
        volume = {
            "id": f"06{n:040x}",
            "name": name,
            "size": body["size"],
            "pool_name": pool["name"],
            "online": True,
            "vol_state": "online",
            "serial_number": f"6f4c0e2b9a1d7e3a6c9ce9{n:010x}",
            "total_usage_bytes": 0,
            "num_snaps": 0,
            "description": body.get("description"),
        }
        data()["volumes"].append(volume)
        return JSONResponse({"data": volume_view(volume)}, status_code=201)

    @app.put("/v1/volumes/{vol_id}")
    async def update_volume(vol_id: str, request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        volume = find("volumes", vol_id)
        if volume is None:
            return error(404, "SM_enoent", "Volume not found")
        body = (await request.json()).get("data") or {}
        if "size" in body:
            if body["size"] < volume["size"] and not body.get("force"):
                return error(400, "SM_vol_size_decrease", "Reducing the size needs force")
            volume["size"] = body["size"]
        if "online" in body:
            if not body["online"] and acrs_of(vol_id=vol_id) and not body.get("force"):
                return error(409, "SM_vol_has_connections", "The volume has connections")
            volume["online"] = bool(body["online"])
            volume["vol_state"] = "online" if volume["online"] else "offline"
        return {"data": volume_view(volume)}

    @app.delete("/v1/volumes/{vol_id}")
    async def delete_volume(vol_id: str, request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        volume = find("volumes", vol_id)
        if volume is None:
            return error(404, "SM_enoent", "Volume not found")
        if volume["online"]:
            return error(409, "SM_vol_not_offline_on_delete", "Take the volume offline first")
        if acrs_of(vol_id=vol_id):
            return error(409, "SM_vol_has_acr", "The volume has access control records")
        data()["volumes"].remove(volume)
        return {"data": {}}

    @app.post("/v1/initiator_groups")
    async def create_igroup(request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        body = (await request.json()).get("data") or {}
        if any(g["name"] == body.get("name") for g in data()["initiator_groups"]):
            return error(409, "SM_eexist", f"Initiator group {body.get('name')} already exists")
        group = {
            "id": f"02{state.next_id():040x}",
            "name": body.get("name"),
            "access_protocol": body.get("access_protocol"),
            "iscsi_initiators": body.get("iscsi_initiators") or [],
            "fc_initiators": body.get("fc_initiators") or [],
        }
        data()["initiator_groups"].append(group)
        return JSONResponse({"data": group}, status_code=201)

    @app.delete("/v1/initiator_groups/{group_id}")
    async def delete_igroup(group_id: str, request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        group = find("initiator_groups", group_id)
        if group is None:
            return error(404, "SM_enoent", "Initiator group not found")
        if acrs_of(initiator_group_id=group_id):
            return error(409, "SM_igroup_in_use", "The initiator group has access records")
        data()["initiator_groups"].remove(group)
        return {"data": {}}

    @app.post("/v1/access_control_records")
    async def create_acr(request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        body = (await request.json()).get("data") or {}
        volume = find("volumes", body.get("vol_id") or "")
        group = find("initiator_groups", body.get("initiator_group_id") or "")
        if volume is None or group is None:
            return error(404, "SM_enoent", "Volume or initiator group not found")
        acr = {
            "id": f"0d{state.next_id():040x}",
            "vol_id": volume["id"],
            "vol_name": volume["name"],
            "initiator_group_id": group["id"],
            "initiator_group_name": group["name"],
        }
        data()["access_control_records"].append(acr)
        return JSONResponse({"data": acr}, status_code=201)

    @app.delete("/v1/access_control_records/{acr_id}")
    async def delete_acr(acr_id: str, request: Request):
        if not authorised(request):
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        acr = find("access_control_records", acr_id)
        if acr is None:
            return error(404, "SM_enoent", "Access control record not found")
        data()["access_control_records"].remove(acr)
        return {"data": {}}

    return app


def build_wsapi(state: State) -> FastAPI:
    def error(status: int, code: int, desc: str) -> JSONResponse:
        return JSONResponse({"code": code, "desc": desc}, status_code=status)

    app = _app(state, error(500, 0, "internal error (simulated)"))
    data = lambda: state.data  # noqa: E731 - replaced on reset

    def authorised(request: Request) -> bool:
        return request.headers.get("x-hp3par-wsapi-sessionkey") in state.sessions

    def named(obj: str, name: str) -> dict | None:
        return next((r for r in data()[obj] if r["name"] == name), None)

    def vluns(**match) -> list[dict]:
        return [v for v in data()["vluns"] if all(v.get(k) == x for k, x in match.items())]

    @app.post("/api/v1/credentials")
    async def login(request: Request):
        body = await request.json()
        if (body.get("user"), body.get("password")) != (USERNAME, PASSWORD):
            return error(403, 5, "invalid username or password")
        key = "0-" + secrets.token_hex(16) + "-wsapi"
        state.sessions.add(key)
        return JSONResponse({"key": key}, status_code=201)

    @app.delete("/api/v1/credentials/{key}")
    async def logout(key: str):
        state.sessions.discard(key)
        state.closed += 1
        return {}

    @app.get("/api/v1/{obj}")
    async def get(obj: str, request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        if obj in state.deny:
            return error(403, 23, "the user does not have permission")
        if obj in ("system", "ports"):
            fresh = wsapi_data(state.node_down)[obj]
            return fresh if obj == "system" else {"total": len(fresh), "members": fresh}
        if obj == "capacity":
            return data()["capacity"]
        if obj not in data():
            return error(404, 7, f"resource {obj} not found")
        return {"total": len(data()[obj]), "members": data()[obj]}

    @app.get("/api/v1/{obj}/{name}")
    async def get_one(obj: str, name: str, request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        if obj not in ("volumes", "cpgs", "hosts"):
            return error(404, 7, f"resource {obj} not found")
        item = named(obj, name)
        if item is None:
            return error(404, 23, f"{obj[:-1]} {name} does not exist")
        return item

    @app.post("/api/v1/volumes")
    async def create_volume(request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        body = await request.json()
        name = body.get("name") or ""
        if not WSAPI_NAME.match(name):
            return error(400, 10, "invalid input: string length exceeds limit or bad characters")
        if named("volumes", name):
            return error(409, 22, "volume exists")
        if not named("cpgs", body.get("cpg") or ""):
            return error(404, 15, "CPG does not exist")
        if not isinstance(body.get("sizeMiB"), int) or body["sizeMiB"] < 256:
            return error(400, 11, "invalid volume size")
        n = state.next_id()
        volume = _wsapi_volume(n, name, body["cpg"], 0, 0)
        volume["sizeMiB"] = body["sizeMiB"]
        volume["comment"] = body.get("comment")
        data()["volumes"].append(volume)
        return JSONResponse(None, status_code=201, headers={"Location": f"/api/v1/volumes/{name}"})

    @app.put("/api/v1/volumes/{name}")
    async def modify_volume(name: str, request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        volume = named("volumes", name)
        if volume is None:
            return error(404, 23, f"volume {name} does not exist")
        body = await request.json()
        if body.get("action") != 3 or not isinstance(body.get("sizeMiB"), int):
            return error(400, 29, "invalid action")
        if body["sizeMiB"] <= 0:
            return error(400, 11, "a volume can only grow")
        volume["sizeMiB"] += body["sizeMiB"]
        return {}

    @app.delete("/api/v1/volumes/{name}")
    async def delete_volume(name: str, request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        volume = named("volumes", name)
        if volume is None:
            return error(404, 23, f"volume {name} does not exist")
        if vluns(volumeName=name):
            return error(409, 34, "the volume is exported")
        if any(v.get("copyOf") == name for v in data()["volumes"]):
            return error(409, 32, "the volume has child volumes (snapshots)")
        data()["volumes"].remove(volume)
        return {}

    @app.post("/api/v1/hosts")
    async def create_host(request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        body = await request.json()
        name = body.get("name") or ""
        if not WSAPI_NAME.match(name):
            return error(400, 10, "invalid host name")
        if named("hosts", name):
            return error(409, 16, "host exists")
        iscsi = [i.lower() for i in body.get("iSCSINames") or []]
        fc = [w.upper() for w in body.get("FCWWNs") or []]
        for h in data()["hosts"]:
            taken = {p["name"] for p in h["iSCSIPaths"]} | {p["wwn"] for p in h["FCPaths"]}
            if taken & (set(iscsi) | set(fc)):
                return error(409, 72, f"a path is already used by host {h['name']}")
        host = {
            "id": state.next_id(),
            "name": name,
            "iSCSIPaths": [{"name": i} for i in iscsi],
            "FCPaths": [{"wwn": w} for w in fc],
        }
        data()["hosts"].append(host)
        return JSONResponse(None, status_code=201)

    @app.delete("/api/v1/hosts/{name}")
    async def delete_host(name: str, request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        host = named("hosts", name)
        if host is None:
            return error(404, 17, f"host {name} does not exist")
        if vluns(hostname=name):
            return error(409, 39, "the host has exported volumes")
        data()["hosts"].remove(host)
        return {}

    @app.post("/api/v1/vluns")
    async def create_vlun(request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        body = await request.json()
        volume, host = body.get("volumeName"), body.get("hostname")
        if not named("volumes", volume or ""):
            return error(404, 23, f"volume {volume} does not exist")
        if not named("hosts", host or ""):
            return error(404, 17, f"host {host} does not exist")
        if vluns(volumeName=volume, hostname=host):
            return error(409, 73, "the volume is already exported to the host")
        lun = body.get("lun", 0)
        if body.get("autoLun"):
            used = {v["lun"] for v in vluns(hostname=host)}
            while lun in used:
                lun += 1
        data()["vluns"].append({"lun": lun, "volumeName": volume, "hostname": host, "active": True})
        return JSONResponse(
            None, status_code=201, headers={"Location": f"/api/v1/vluns/{volume},{lun},{host}"}
        )

    @app.delete("/api/v1/vluns/{vlun}")
    async def delete_vlun(vlun: str, request: Request):
        if not authorised(request):
            return error(403, 6, "invalid session key")
        parts = vlun.split(",")
        if len(parts) < 3:
            return error(400, 10, "give volume,lun,host")
        found = vluns(volumeName=parts[0], lun=int(parts[1]), hostname=parts[2])
        if not found:
            return error(404, 19, f"VLUN {vlun} does not exist")
        data()["vluns"].remove(found[0])
        return {}

    return app


@dataclass
class Running:
    state: State
    port: int
    server: uvicorn.Server
    thread: threading.Thread

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


def start(kind: str, host: str = "127.0.0.1", port: int = 0, page_size: int = 100) -> Running:
    """Serve a simulator ("nimble" or "wsapi") from a background thread. Port 0: a free one."""
    import socket

    if port == 0:
        with socket.socket() as s:
            s.bind((host, 0))
            port = s.getsockname()[1]
    state = State(kind=kind, page_size=page_size)
    key, cert = self_signed(Path(tempfile.mkdtemp(prefix=f"hpesim-{kind}-")))
    config = uvicorn.Config(
        build_nimble(state) if kind == "nimble" else build_wsapi(state),
        host=host,
        port=port,
        log_level="warning",
        ssl_keyfile=str(key),
        ssl_certfile=str(cert),
        lifespan="off",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError(f"the HPE {kind} simulator did not start")
        time.sleep(0.05)
    return Running(state, port, server, thread)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=("nimble", "wsapi"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    running = start(args.kind, args.host, args.port)
    print(f"HPE {args.kind} simulator on https://{args.host}:{running.port} ({USERNAME})")
    try:
        running.thread.join()
    except KeyboardInterrupt:
        running.stop()
