"""A simulator of the HPE Morpheus (VM Essentials) REST API, read only, over HTTPS.

The answers follow the field names of Morpheus' Go SDK and CLI. Inventory: cloud "DC-Lisboa"
with the VM Essentials cluster "hvm-prod" (type mvm-cluster, hosts hvm01 and hvm02), a
standalone KVM host kvm-lab outside any cluster, five VMs, two datastores and three networks.

    python -m tests.morpheussim --port 9443

User "dcm-reader", password "morpheus-pass-4417". Every list is paged (``max``, ``offset``,
``meta.total``) with at most ``page_size`` items per page, so clients must follow the pages.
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
from urllib.parse import parse_qs

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from tests.ontapsim import self_signed

USERNAME = "dcm-reader"
PASSWORD = "morpheus-pass-4417"
VERSION = "8.0.5"
GiB = 1024**3

ZONE = {"id": 1, "name": "DC-Lisboa"}


def _iface(id_, name, mac, ip=None, net=None, code="ethernet", primary=False):
    """A host interface: a NIC, a bond, a bridge or a VLAN sub-interface (bond0.10)."""
    return {
        "id": id_,
        "name": name,
        "macAddress": mac,
        "ipAddress": ip,
        "network": {"id": net, "name": NET_NAMES[net]} if net else None,
        "type": {"code": code, "name": code.title()},
        "active": True,
        "primaryInterface": primary,
    }


def _hvm_ifaces(n: int) -> list[dict]:
    """An HVM host: two 25G ports in bond0 (VMs and, on bond0.10, management), and a
    third port used on its own for iSCSI, on the iSCSI-A network (VLAN 30)."""
    base = 900 + n * 10
    mac = f"B4:7A:F1:00:2{n}"
    return [
        _iface(base, "ens1f0", f"{mac}:01"),
        _iface(base + 1, "ens1f1", f"{mac}:01"),  # bonded: the bond's MAC
        _iface(base + 2, "bond0", f"{mac}:01", code="bond"),
        _iface(base + 3, "bond0.10", f"{mac}:01", f"10.20.0.2{n}", 13, "vlan", True),
        _iface(base + 4, "ens2f0", f"{mac}:10", f"10.0.2.2{n}", 14),
    ]


def _host(id_, name, ip, macs, status="provisioned", power="on", ifaces=None):
    return {
        "id": id_,
        "uuid": f"5c3f2a10-0000-4000-8000-0000000000{id_:02d}",
        "name": name,
        "hostname": f"{name}.lab.local",
        "externalIp": ip,
        "internalIp": ip,
        "zone": ZONE,
        "computeServerType": {
            "id": 300,
            "code": "mvmHypervisor",
            "name": "HVM Host",
            "managed": True,
            "vmHypervisor": True,
        },
        "serverOs": {"name": "ubuntu 22.04", "osVersion": "22.04"},
        "platformVersion": "22.04",
        "status": status,
        "powerState": power,
        "maxCores": 64,
        "coresPerSocket": 32,
        "maxMemory": 512 * GiB,
        "maxStorage": 960 * GiB,
        "parentServer": None,
        "interfaces": ifaces
        or [
            {
                "id": 900 + i,
                "name": n,
                "macAddress": m,
                "ipAddress": ip if i == 0 else None,
                "active": True,
                "primaryInterface": i == 0,
            }
            for i, (n, m) in enumerate(macs)
        ],
        "volumes": [],
    }


def _vm(
    id_, name, parent, power, cores, mem_gib, nics, volumes, os_name="ubuntu 22.04", agent=True
):
    return {
        "id": id_,
        "uuid": f"8e1d7c20-0000-4000-8000-0000000001{id_:02d}",
        "name": name,
        "hostname": name,
        "externalIp": nics[0][2] if nics else None,
        "internalIp": nics[0][2] if nics else None,
        "zone": ZONE,
        "parentServer": {"id": parent, "name": None} if parent else None,
        "computeServerType": {"id": 301, "code": "mvmVm", "name": "HVM VM", "managed": True},
        "serverOs": {"name": os_name},
        "osType": "linux" if "ubuntu" in os_name else "windows",
        "status": "provisioned",
        "powerState": power,
        "maxCores": cores,
        "coresPerSocket": 1,
        "maxMemory": mem_gib * GiB,
        "maxStorage": sum(v[1] for v in volumes) * GiB,
        "stats": {"usedStorage": sum(v[1] for v in volumes) * GiB // 3},
        "agentInstalled": agent,
        "agentVersion": "5.4.1" if agent else None,
        "interfaces": [
            {
                "id": 2000 + id_ * 10 + i,
                "name": f"eth{i}",
                "macAddress": mac,
                "ipAddress": ip,
                "network": {"id": net, "name": NET_NAMES[net]},
                "active": True,
            }
            for i, (net, mac, ip) in enumerate(nics)
        ],
        "volumes": [
            {
                "id": 5000 + id_ * 10 + i,
                "name": n,
                "maxStorage": size * GiB,
                "datastoreId": ds,
                "rootVolume": i == 0,
            }
            for i, (n, size, ds) in enumerate(volumes)
        ],
    }


NET_NAMES = {11: "VLAN120-Prod", 12: "VLAN130-DB", 13: "Mgmt", 14: "iSCSI-A"}


@dataclass
class State:
    page_size: int = 100
    tokens: set[str] = field(default_factory=set)
    requests: list[str] = field(default_factory=list)
    hosts: list[dict] = field(default_factory=list)
    vms: list[dict] = field(default_factory=list)
    clusters: list[dict] = field(default_factory=list)
    datastores: dict[int, list[dict]] = field(default_factory=dict)
    networks: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.tokens.clear()
        self.requests.clear()
        self.hosts = [
            _host(
                1,
                "hvm01",
                "10.20.0.21",
                [],
                ifaces=_hvm_ifaces(1),
            ),
            _host(
                2,
                "hvm02",
                "10.20.0.22",
                [],
                ifaces=_hvm_ifaces(2),
            ),
            _host(
                3,
                "kvm-lab",
                "10.20.0.30",
                [("eno1", "3C:FD:FE:00:30:01")],
                power="off",
                status="failed",
            ),
        ]
        self.vms = [
            _vm(
                1,
                "web01",
                1,
                "on",
                4,
                8,
                [(11, "00:16:3E:00:01:01", "10.120.0.11")],
                [("root", 60, 21), ("data", 100, 21)],
            ),
            _vm(
                2,
                "web02",
                2,
                "on",
                4,
                8,
                [(11, "00:16:3E:00:02:01", "10.120.0.12")],
                [("root", 60, 21)],
            ),
            _vm(
                3,
                "db01",
                2,
                "on",
                16,
                64,
                [(12, "00:16:3E:00:03:01", "10.130.0.5"), (13, "00:16:3E:00:03:02", None)],
                [("root", 80, 21), ("pgdata", 500, 22)],
            ),
            _vm(
                4,
                "win-jump",
                1,
                "off",
                2,
                4,
                [(13, "00:16:3E:00:04:01", None)],
                [("root", 80, 22)],
                os_name="windows server 2022",
                agent=False,
            ),
            _vm(5, "lab-test", 3, "suspended", 1, 2, [], [("root", 20, None)]),
        ]
        self.clusters = [
            {
                "id": 7,
                "name": "hvm-prod",
                "type": {"id": 40, "name": "HPE VM Cluster", "code": "mvm-cluster"},
                "zone": ZONE,
                "status": "ok",
                "enabled": True,
                "servers": [
                    {"id": 1, "name": "hvm01", "computeServerType": {"code": "mvmHypervisor"}},
                    {"id": 2, "name": "hvm02", "computeServerType": {"code": "mvmHypervisor"}},
                ],
            },
            # A Kubernetes cluster on the same appliance: not virtualisation, left out.
            {
                "id": 8,
                "name": "k8s-apps",
                "type": {"id": 41, "name": "Kubernetes Cluster", "code": "kubernetes-cluster"},
                "zone": ZONE,
                "servers": [{"id": 90, "name": "k8s-master"}],
            },
        ]
        self.datastores = {
            7: [
                {
                    "id": 21,
                    "name": "gfs2-san01",
                    "type": "gfs2",
                    "storageSize": 4096 * GiB,
                    "freeSpace": 3072 * GiB,
                    "online": True,
                    "active": True,
                    "zone": ZONE,
                },
                {
                    "id": 22,
                    "name": "nfs-vmstore",
                    "type": "nfs",
                    "storageSize": 2048 * GiB,
                    "freeSpace": 1024 * GiB,
                    "online": True,
                    "active": True,
                    "zone": ZONE,
                },
            ],
            8: [],
        }
        self.networks = [
            {
                "id": 11,
                "name": "VLAN120-Prod",
                "displayName": None,
                "vlanId": 120,
                "bridgeInterface": "bond0",
                "type": {"id": 1, "name": "VLAN", "code": "mvm-vlan"},
                "zone": ZONE,
                "cidr": "10.120.0.0/24",
            },
            {
                "id": 12,
                "name": "VLAN130-DB",
                "vlanId": 130,
                "bridgeInterface": "bond0",
                "type": {"id": 1, "name": "VLAN", "code": "mvm-vlan"},
                "zone": ZONE,
            },
            {
                "id": 13,
                "name": "Mgmt",
                "vlanId": None,
                "type": {"id": 2, "name": "Bridge", "code": "mvm-bridge"},
                "zone": ZONE,
            },
            {
                "id": 14,
                "name": "iSCSI-A",
                "vlanId": 30,
                "bridgeInterface": "ens2f0",
                "type": {"id": 1, "name": "VLAN", "code": "mvm-vlan"},
                "zone": ZONE,
            },
        ]


def build_app(state: State) -> FastAPI:
    app = FastAPI()

    def page(key: str, items: list[dict], max_: int, offset: int) -> dict:
        size = min(max_, state.page_size)
        return {
            key: items[offset : offset + size],
            "meta": {
                "total": len(items),
                "size": len(items[offset : offset + size]),
                "max": max_,
                "offset": offset,
            },
        }

    def authorised(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        return header.startswith("Bearer ") and header[7:] in state.tokens

    def denied() -> JSONResponse:
        return JSONResponse({"error": "invalid_token"}, status_code=401)

    @app.middleware("http")
    async def log(request: Request, call_next):
        state.requests.append(f"{request.method} {request.url.path}?{request.url.query}")
        return await call_next(request)

    @app.post("/oauth/token")
    async def token(
        request: Request,
        client_id: str = Query(),
        grant_type: str = Query(),
        username: str = Query(),
        scope: str = Query("write"),
    ):
        # The password comes in a form body (parsed here: no python-multipart needed).
        form = parse_qs((await request.body()).decode())
        password = (form.get("password") or [""])[0]
        if client_id != "morph-api" or grant_type != "password":
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        if (username, password) != (USERNAME, PASSWORD):
            return JSONResponse(
                {"error": "invalid_grant", "error_description": "Bad credentials"},
                status_code=400,
            )
        value = secrets.token_hex(16)
        state.tokens.add(value)
        return {
            "access_token": value,
            "refresh_token": secrets.token_hex(16),
            "expires_in": 43199,
            "scope": scope,
            "token_type": "bearer",
        }

    @app.get("/api/ping")
    async def ping():
        return {"success": True, "buildVersion": VERSION, "applianceUrl": "https://hvm-mgr"}

    @app.get("/api/servers")
    async def servers(
        request: Request,
        max: int = 25,
        offset: int = 0,
        vmHypervisor: bool | None = None,  # noqa: N803 - the API's name
        vm: bool | None = None,
    ):
        if not authorised(request):
            return denied()
        items = state.hosts + state.vms
        if vmHypervisor:
            items = state.hosts
        elif vm:
            items = state.vms
        return page("servers", items, max, offset)

    @app.get("/api/clusters")
    async def clusters(request: Request, max: int = 25, offset: int = 0):
        if not authorised(request):
            return denied()
        return page("clusters", state.clusters, max, offset)

    @app.get("/api/clusters/{cluster_id}/datastores")
    async def datastores(request: Request, cluster_id: int, max: int = 25, offset: int = 0):
        if not authorised(request):
            return denied()
        if cluster_id not in state.datastores:
            return JSONResponse({"success": False, "msg": "Cluster not found"}, status_code=404)
        return page("datastores", state.datastores[cluster_id], max, offset)

    @app.get("/api/networks")
    async def networks(request: Request, max: int = 25, offset: int = 0):
        if not authorised(request):
            return denied()
        return page("networks", state.networks, max, offset)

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


def start(host: str = "127.0.0.1", port: int = 0, page_size: int = 100) -> Running:
    """Serve the simulator from a background thread. Port 0 picks a free one."""
    import socket

    if port == 0:
        with socket.socket() as s:
            s.bind((host, 0))
            port = s.getsockname()[1]
    state = State(page_size=page_size)
    key, cert = self_signed(Path(tempfile.mkdtemp(prefix="morpheussim-")))
    config = uvicorn.Config(
        build_app(state),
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
            raise RuntimeError("the Morpheus simulator did not start")
        time.sleep(0.05)
    return Running(state, port, server, thread)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9443)
    parser.add_argument("--page-size", type=int, default=2)
    args = parser.parse_args()
    running = start(args.host, args.port, args.page_size)
    print(f"Morpheus simulator listening on https://{args.host}:{args.port}", flush=True)
    try:
        running.thread.join()
    except KeyboardInterrupt:
        running.stop()
