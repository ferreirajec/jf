"""A simulator of the HPE SimpliVity REST API of an OmniStack Virtual Controller, read only,
over HTTPS.

Field names as in HPE's SimpliVity SDKs. The federation has two clusters:

- "SVT-Lisboa": nodes hvm01 and hvm02 (the same hosts the Morpheus simulator reports), on
  OmniStack 4.2.1.410, Arbiter 10.20.0.50 connected, 40 % of the capacity used, healthy
  hardware.
- "SVT-Porto": nodes svt-por01 and svt-por02, half-way through an upgrade: svt-por01 already on
  4.2.1.410 but not committed, svt-por02 still on 4.1.3.220 with its virtual controller FAULTY.
  The Arbiter 10.30.0.50 is not connected, 92 % of the capacity is used, a disk of svt-por01 has
  failed and an SSD of svt-por02 has 8 % of its life left. Its datastore "DS-Scratch" has a
  single replica.

    python -m tests.simplivitysim --port 9444

User "svc-dcm-svt", password "svt-pass-7731". Lists are paged (``limit``, ``offset``,
``count``) with at most ``page_size`` items per page.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tests.ontapsim import self_signed

USERNAME = "svc-dcm-svt"
PASSWORD = "svt-pass-7731"
NEW, OLD = "4.2.1.410", "4.1.3.220"
TiB = 1024**4
GiB = 1024**3

LIS, POR = "c-lis-0001", "c-por-0002"


def _cluster(id_, name, version, members, arbiter, connected, allocated, used, dc):
    return {
        "id": id_,
        "name": name,
        "version": version,
        "members": members,
        "hypervisor_type": "KVM",
        "hypervisor_object_parent_name": dc,
        "arbiter_address": arbiter,
        "arbiter_configured": True,
        "arbiter_required": True,
        "arbiter_connected": connected,
        "upgrade_state": "SUCCESS",
        "allocated_capacity": allocated,
        "used_capacity": used,
        "free_space": allocated - used,
        "stored_virtual_machine_data": used * 3,
        "capacity_savings": used * 2,
        "efficiency_ratio": "3.1 : 1",
        "deduplication_ratio": "2.2 : 1",
        "compression_ratio": "1.4 : 1",
        "time_zone": "Europe/Lisbon",
    }


def _host(id_, name, cluster, ip, version, state="ALIVE", rollback=False, levels=(5, 5)):
    return {
        "id": id_,
        "name": name,
        "omnistack_cluster_id": cluster,
        "model": "HPE SimpliVity 380 Gen10 Plus",
        "version": version,
        "state": state,
        "upgrade_state": "SUCCESS",
        "can_rollback": rollback,
        "current_feature_level": levels[0],
        "potential_feature_level": levels[1],
        "management_ip": ip,
        "storage_ip": ip.replace("10.", "172.", 1),
        "federation_ip": ip.replace("10.", "192.", 1),
        "virtual_controller_name": f"OmniStackVC-{ip.replace('.', '-')}",
        "hypervisor_management_system": "10.20.0.10",
        "hypervisor_management_system_name": "hvm-mgr",
        "compute_cluster_name": "hvm-prod" if cluster == LIS else "svt-porto",
        "allocated_capacity": 20 * TiB,
        "used_capacity": 8 * TiB,
        "free_space": 12 * TiB,
    }


def _drive(slot, serial, status="Healthy", health="HEALTHY", life="97%"):
    return {
        "slot": slot,
        "serial_number": serial,
        "model_number": "MZ7KH1T9HAJR",
        "firmware_revision": "HPG3",
        "status": status,
        "health": health,
        "capacity": 1920 * GiB,
        "life_remaining": life,
        "media_type": "SSD",
        "wwn": f"5002538e{serial[-8:]}",
    }


def _hardware(serial, drives, status="GREEN"):
    return {
        "host": {
            "name": serial,
            "serial_number": serial,
            "manufacturer": "HPE",
            "model_number": "HPE SimpliVity 380 Gen10 Plus",
            "firmware_revision": "U46 v2.80",
            "status": status,
            "raid_card": {"status": "GREEN", "product_name": "HPE Smart Array P816i-a"},
            "battery": {"status": "GREEN"},
            # Drives show up both in the logical drive and in its drive set.
            "logical_drives": [
                {"drive_sets": [{"physical_drives": drives}, {"physical_drives": drives[:1]}]}
            ],
        }
    }


@dataclass
class State:
    page_size: int = 100
    tokens: set[str] = field(default_factory=set)
    requests: list[str] = field(default_factory=list)
    clusters: list[dict] = field(default_factory=list)
    hosts: list[dict] = field(default_factory=list)
    datastores: list[dict] = field(default_factory=list)
    hardware: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.tokens.clear()
        self.requests.clear()
        self.hosts = [
            _host("h-lis-01", "hvm01.lab.local", LIS, "10.20.0.21", NEW),
            _host("h-lis-02", "hvm02.lab.local", LIS, "10.20.0.22", NEW),
            _host(
                "h-por-01",
                "svt-por01.lab.local",
                POR,
                "10.30.0.21",
                NEW,
                rollback=True,
                levels=(4, 5),
            ),
            _host(
                "h-por-02",
                "svt-por02.lab.local",
                POR,
                "10.30.0.22",
                OLD,
                state="FAULTY",
                levels=(4, 4),
            ),
        ]
        self.clusters = [
            _cluster(
                LIS,
                "SVT-Lisboa",
                NEW,
                ["h-lis-01", "h-lis-02"],
                "10.20.0.50",
                True,
                40 * TiB,
                16 * TiB,
                "DC-Lisboa",
            ),
            # A cluster half-way through an upgrade reports its lowest version.
            _cluster(
                POR,
                "SVT-Porto",
                OLD,
                ["h-por-01", "h-por-02"],
                "10.30.0.50",
                False,
                40 * TiB,
                int(36.8 * TiB),
                "DC-Porto",
            ),
        ]
        self.datastores = [
            {
                "id": "ds-1",
                "name": "DS-Lisboa-01",
                "omnistack_cluster_id": LIS,
                "omnistack_cluster_name": "SVT-Lisboa",
                "size": 10 * TiB,
                "policy_name": "Daily",
                "single_replica": False,
                "mount_directory": "/mnt/svt/DS-Lisboa-01",
                "deleted": False,
            },
            {
                "id": "ds-2",
                "name": "DS-Porto-01",
                "omnistack_cluster_id": POR,
                "omnistack_cluster_name": "SVT-Porto",
                "size": 10 * TiB,
                "policy_name": "Daily",
                "single_replica": False,
                "mount_directory": "/mnt/svt/DS-Porto-01",
                "deleted": False,
            },
            {
                "id": "ds-3",
                "name": "DS-Scratch",
                "omnistack_cluster_id": POR,
                "omnistack_cluster_name": "SVT-Porto",
                "size": 2 * TiB,
                "policy_name": "None",
                "single_replica": True,
                "mount_directory": "/mnt/svt/DS-Scratch",
                "deleted": False,
            },
            {
                "id": "ds-4",
                "name": "DS-Old",
                "omnistack_cluster_id": POR,
                "omnistack_cluster_name": "SVT-Porto",
                "size": TiB,
                "policy_name": "Daily",
                "single_replica": True,
                "mount_directory": None,
                "deleted": True,
            },
        ]
        healthy = lambda p: [_drive(i, f"S4{p}NX0R{i:06d}") for i in range(1, 5)]  # noqa: E731
        por01 = healthy("P1")
        por01[2] = _drive(3, "S4P1NX0R000003", status="Failed", health="FAILED", life="0%")
        por02 = healthy("P2")
        por02[1] = _drive(2, "S4P2NX0R000002", life="8%")
        self.hardware = {
            "h-lis-01": _hardware("CZJ0410A01", healthy("L1")),
            "h-lis-02": _hardware("CZJ0410A02", healthy("L2")),
            "h-por-01": _hardware("CZJ0410B01", por01),
            "h-por-02": _hardware("CZJ0410B02", por02),
        }


def build_app(state: State) -> FastAPI:
    app = FastAPI()

    def page(key: str, items: list[dict], limit: int, offset: int) -> dict:
        size = min(limit, state.page_size)
        chunk = items[offset : offset + size]
        return {key: chunk, "count": len(items), "limit": limit, "offset": offset}

    def authorised(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        return header.startswith("Bearer ") and header[7:] in state.tokens

    def denied() -> JSONResponse:
        return JSONResponse(
            {"error": "invalid_token", "error_description": "Invalid access token"},
            status_code=401,
        )

    @app.middleware("http")
    async def log(request: Request, call_next):
        state.requests.append(f"{request.method} {request.url.path}?{request.url.query}")
        return await call_next(request)

    @app.post("/api/oauth/token")
    async def token(request: Request):
        expected = "Basic " + base64.b64encode(b"simplivity:").decode()
        if request.headers.get("authorization") != expected:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        # Form body parsed here: no python-multipart needed.
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
        if form.get("grant_type") != "password":
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
        if (form.get("username"), form.get("password")) != (USERNAME, PASSWORD):
            return JSONResponse(
                {"error": "invalid_grant", "error_description": "Bad credentials"},
                status_code=400,
            )
        value = secrets.token_hex(16)
        state.tokens.add(value)
        return {
            "access_token": value,
            "token_type": "bearer",
            "expires_in": 86399,
            "scope": "read write",
            "updated_at": 1765584000000,
        }

    @app.get("/api/version")
    async def version(request: Request):
        if not authorised(request):
            return denied()
        return {"REST_API_Version": "1.21", "SVTFS_Version": NEW}

    @app.get("/api/omnistack_clusters")
    async def clusters(request: Request, limit: int = 500, offset: int = 0):
        if not authorised(request):
            return denied()
        return page("omnistack_clusters", state.clusters, limit, offset)

    @app.get("/api/hosts")
    async def hosts(request: Request, limit: int = 500, offset: int = 0):
        if not authorised(request):
            return denied()
        return page("hosts", state.hosts, limit, offset)

    @app.get("/api/hosts/{host_id}/hardware")
    async def hardware(request: Request, host_id: str):
        if not authorised(request):
            return denied()
        if host_id not in state.hardware:
            return JSONResponse({"message": "host not found"}, status_code=404)
        return state.hardware[host_id]

    @app.get("/api/datastores")
    async def datastores(request: Request, limit: int = 500, offset: int = 0):
        if not authorised(request):
            return denied()
        return page("datastores", state.datastores, limit, offset)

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
    key, cert = self_signed(Path(tempfile.mkdtemp(prefix="simplivitysim-")))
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
            raise RuntimeError("the SimpliVity simulator did not start")
        time.sleep(0.05)
    return Running(state, port, server, thread)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9444)
    parser.add_argument("--page-size", type=int, default=2)
    args = parser.parse_args()
    running = start(args.host, args.port, args.page_size)
    print(f"SimpliVity simulator listening on https://{args.host}:{args.port}", flush=True)
    try:
        running.thread.join()
    except KeyboardInterrupt:
        running.stop()
