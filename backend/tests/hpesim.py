"""Simulators of the two HPE storage APIs, read only, over HTTPS.

- ``nimble``: the NimbleOS REST API (HPE Alletra 5000/6000, Nimble). Group "nimble-grp01" of
  one Alletra 6030 (controllers A and B, one expansion shelf), pool "default", four
  volumes (one offline), iSCSI on subnet "iscsi-a" (VLAN 30) and two FC ports per
  controller. Every list is paged (``startRow`` / ``endRow`` / ``totalRows``).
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


@dataclass
class State:
    kind: str
    page_size: int = 100
    requests: list[str] = field(default_factory=list)
    sessions: set[str] = field(default_factory=set)
    closed: int = 0
    node_down: bool = False
    deny: set[str] = field(default_factory=set)  # paths answered 403 (a limited role)

    def reset(self) -> None:
        self.requests.clear()
        self.sessions.clear()
        self.closed = 0
        self.node_down = False
        self.deny = set()


def _app(state: State) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def log(request: Request, call_next):
        query = f"?{request.url.query}" if request.url.query else ""
        state.requests.append(f"{request.method} {request.url.path}{query}")
        return await call_next(request)

    return app


def build_nimble(state: State) -> FastAPI:
    app = _app(state)

    def error(status: int, code: str, text: str) -> JSONResponse:
        return JSONResponse({"messages": [{"code": code, "text": text}]}, status_code=status)

    @app.post("/v1/tokens")
    async def login(request: Request):
        data = (await request.json()).get("data") or {}
        if (data.get("username"), data.get("password")) != (USERNAME, PASSWORD):
            return error(401, "SM_http_unauthorized", "Authentication failed")
        token = secrets.token_hex(16)
        state.sessions.add(token)
        return {"data": {"id": "1f" + token[:8], "session_token": token, "username": USERNAME}}

    @app.delete("/v1/tokens/{token_id}")
    async def logout(token_id: str, request: Request):
        state.sessions.discard(request.headers.get("x-auth-token", ""))
        state.closed += 1
        return {"data": {}}

    @app.get("/v1/{obj}/detail")
    async def detail(obj: str, request: Request, startRow: int = 0, endRow: int | None = None):  # noqa: N803
        if request.headers.get("x-auth-token") not in state.sessions:
            return error(401, "SM_http_unauthorized", "Session token is invalid")
        if obj in state.deny:
            return error(403, "SM_http_forbidden", "Permission denied")
        rows = nimble_data(state.node_down).get(obj)
        if rows is None:
            return error(404, "SM_http_not_found", f"Object {obj} not found")
        end = min(endRow if endRow is not None else len(rows), startRow + state.page_size)
        return {
            "startRow": startRow,
            "endRow": end,
            "totalRows": len(rows),
            "data": rows[startRow:end],
        }

    return app


def build_wsapi(state: State) -> FastAPI:
    app = _app(state)

    def error(status: int, code: int, desc: str) -> JSONResponse:
        return JSONResponse({"code": code, "desc": desc}, status_code=status)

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
        if request.headers.get("x-hp3par-wsapi-sessionkey") not in state.sessions:
            return error(403, 6, "invalid session key")
        if obj in state.deny:
            return error(403, 23, "the user does not have permission")
        data = wsapi_data(state.node_down)
        if obj in ("system", "capacity"):
            return data[obj]
        if obj not in data:
            return error(404, 7, f"resource {obj} not found")
        return {"total": len(data[obj]), "members": data[obj]}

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
