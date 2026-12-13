"""A small imitation of the NetApp ONTAP REST API, over HTTPS with a self-signed
certificate. Used by the tests and by the CI smoke test.

    python -m tests.ontapsim --host 127.0.0.1 --port 8443

Login ``admin`` / ``netapp123!``. It answers the calls the DataCenter Manager makes:
cluster, nodes, aggregates, SVMs, volumes, LUNs, export policies, igroups and LUN maps,
what the update readiness checks read (HA, LIFs, ports, iSCSI sessions, disks, events),
with asynchronous jobs for volume changes (``running`` on the first poll), and the software
update of the cluster: package download, update checks and a rolling update node by node.

Packages it can "download" (any URL ending in the file name): see ``PACKAGES``.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import ipaddress
import secrets
import tempfile
import threading
import time
import uuid as uuidlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

USERNAME = "admin"
PASSWORD = "netapp123!"
GIB = 1024**3
TIB = 1024**4
PROTOCOLS = ("nfs", "cifs", "iscsi", "fcp", "nvme")
START_VERSION = "9.14.1P3"
# File name on the web server -> the ONTAP version inside.
PACKAGES = {
    "9151_q_image.tgz": "9.15.1",
    "9141P6_q_image.tgz": "9.14.1P6",
    "9131P8_q_image.tgz": "9.13.1P8",
}
MANUAL_CHECKS = {
    "update_check": "Manual checks",
    "status": "warning",
    "issue": {"message": "Manual validation checks need to be performed."},
    "action": {"message": "Refer to the Upgrade Advisor plan for the checks to perform."},
}


def version_key(version: str) -> tuple[int, ...]:
    """9.14.1P3 -> (9, 14, 1, 3); 9.15.1 -> (9, 15, 1, 0)."""
    import re

    parts = [int(n) for n in re.findall(r"\d+", version.split("P")[0])][:3]
    patch = re.search(r"P(\d+)", version)
    return (*parts, int(patch.group(1)) if patch else 0)


def release(version: str) -> dict:
    g, ma, mi, _ = version_key(version)
    return {
        "full": f"NetApp Release {version}: Thu Mar 07 11:22:33 UTC 2024",
        "generation": g,
        "major": ma,
        "minor": mi,
    }


SERIAL_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _uuid() -> str:
    return str(uuidlib.uuid4())


def _get(data: Any, path: str) -> Any:
    for key in path.split("."):
        if isinstance(data, list):
            data = data[0] if data else None
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


class OntapError(Exception):
    def __init__(self, status: int, message: str, code: str = "1"):
        self.status, self.message, self.code = status, message, code


@dataclass
class State:
    page_size: int = 100
    fail_next_job: str | None = None  # message of the next job failure (tests)
    seconds_per_node: float = 0.5  # how long the update of one node takes
    fail_update_on_node: int | None = None  # tests: the update pauses on this node (1-based)
    validation_error: str | None = None  # tests: the update checks report this error
    packages: list[dict] = field(default_factory=list)
    update: dict | None = None  # the update in progress or finished
    last_validation: list[dict] = field(default_factory=list)
    cluster: dict = field(default_factory=dict)
    nodes: list[dict] = field(default_factory=list)
    aggregates: dict[str, dict] = field(default_factory=dict)
    svms: dict[str, dict] = field(default_factory=dict)
    volumes: dict[str, dict] = field(default_factory=dict)
    luns: dict[str, dict] = field(default_factory=dict)
    policies: dict[str, dict] = field(default_factory=dict)
    igroups: dict[str, dict] = field(default_factory=dict)
    maps: list[dict] = field(default_factory=list)
    # What the update readiness checks read (HA, network, paths, disks, events...).
    lifs: list[dict] = field(default_factory=list)
    fc_lifs: list[dict] = field(default_factory=list)
    ports: list[dict] = field(default_factory=list)
    iscsi_sessions: list[dict] = field(default_factory=list)
    fc_logins: list[dict] = field(default_factory=list)
    disks: list[dict] = field(default_factory=list)
    cifs_sessions: list[dict] = field(default_factory=list)
    snapmirror: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    autosupport: dict = field(default_factory=dict)
    jobs: dict[str, dict] = field(default_factory=dict)
    requests: list[str] = field(default_factory=list)  # "METHOD path" of every change

    def __post_init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.fail_next_job = None
        self.fail_update_on_node = None
        self.validation_error = None
        self.requests = []
        self.packages = [{"version": START_VERSION, "create_time": "2024-03-10T09:00:00Z"}]
        self.update = None
        self.last_validation = []
        self.cluster = {
            "name": "ontap-lab",
            "uuid": "0b1c2d3e-4f50-11ee-9a6b-00a098d39e12",
            "version": release(START_VERSION),
        }
        self.nodes = [
            {
                "name": f"ontap-lab-0{n}",
                "uuid": _uuid(),
                "model": "AFF-A250",
                "serial_number": f"72194800012{n}",
                "uptime": 3_888_000,
                "state": "up",
                "membership": "member",
                "version": release(START_VERSION),
                "ha": {
                    "enabled": True,
                    "auto_giveback": True,
                    "partners": [{"name": f"ontap-lab-0{3 - n}"}],
                    "takeover": {"state": "not_attempted"},
                    "giveback": {"state": "nothing_to_giveback"},
                    "interconnect": {"adapter": "MVIA-RDMA", "state": "up"},
                },
                "service_processor": {"state": "online"},
            }
            for n in (1, 2)
        ]
        self.reset_readiness()
        self.aggregates = {}
        for name, node, used in (
            ("aggr1_n1", "ontap-lab-01", 8 * TIB),
            ("aggr1_n2", "ontap-lab-02", 16.5 * TIB),
        ):
            self.add_aggregate(name, node, 20 * TIB, int(used))
        self.svms = {}
        for name, enabled, state in (
            ("svm_nfs", ("nfs", "cifs"), "running"),
            ("svm_san", ("iscsi", "fcp"), "running"),
            ("svm_old", ("nfs",), "stopped"),
        ):
            u = _uuid()
            self.svms[u] = {
                "uuid": u,
                "name": name,
                "state": state,
                **{p: {"enabled": p in enabled} for p in PROTOCOLS},
            }
        self.volumes, self.luns, self.policies, self.igroups, self.maps, self.jobs = (
            {},
            {},
            {},
            {},
            [],
            {},
        )
        self.add_policy("svm_nfs", "default", ["0.0.0.0/0"])
        for svm in ("svm_nfs", "svm_san", "svm_old"):
            self.add_volume(
                f"{svm}_root",
                svm,
                "aggr1_n1",
                GIB,
                used=int(0.01 * GIB),
                path="/",
                root=True,
                charge=False,
            )
        self.add_volume(
            "home",
            "svm_nfs",
            "aggr1_n1",
            2 * TIB,
            used=int(1.2 * TIB),
            path="/home",
            policy="default",
            charge=False,
        )
        self.add_volume(
            "vm_ds01",
            "svm_nfs",
            "aggr1_n2",
            4 * TIB,
            used=3 * TIB,
            path="/vm_ds01",
            policy="default",
            charge=False,
        )
        self.add_volume("sql_data", "svm_san", "aggr1_n1", TIB, used=400 * GIB, charge=False)
        lun = self.add_lun("/vol/sql_data/lun0", "svm_san", 600 * GIB, "windows")
        group = self.add_igroup(
            "sql_hosts", "svm_san", "windows", ["iqn.1991-05.com.microsoft:sql01"]
        )
        self.maps.append({"lun": lun, "igroup": group})
        # Two iSCSI sessions per node for the SQL host: paths through both nodes.
        self.iscsi_sessions = [
            {
                "svm": {"name": "svm_san"},
                "initiator": {"name": "iqn.1991-05.com.microsoft:sql01"},
                "tsih": number,
                "connections": [{"cid": 1, "interface": {"name": lif}}],
            }
            for number, lif in enumerate(
                ("iscsi_n1_a", "iscsi_n1_b", "iscsi_n2_a", "iscsi_n2_b"), start=1
            )
        ]

    def reset_readiness(self) -> None:
        nodes = [n["name"] for n in self.nodes]
        self.ports = []
        for node in nodes:
            for port, domain in (
                ("e0a", "Cluster"),
                ("e0b", "Cluster"),
                ("e0M", "Default"),
                ("e0c", "Default"),
                ("e0d", "iscsi_a"),
                ("e0e", "iscsi_b"),
            ):
                self.ports.append(
                    {
                        "name": port,
                        "node": {"name": node},
                        "state": "up",
                        "enabled": True,
                        "broadcast_domain": {"name": domain},
                    }
                )

        def lif(name, svm, node, port, policy, address, failover="broadcast_domain_wide"):
            return {
                "name": name,
                "svm": {"name": svm} if svm else None,
                "scope": "svm" if svm else "cluster",
                "state": "up",
                "enabled": True,
                "ip": {"address": address},
                "service_policy": {"name": policy},
                "location": {
                    "home_node": {"name": node},
                    "home_port": {"name": port},
                    "node": {"name": node},
                    "port": {"name": port},
                    "is_home": True,
                    "failover": failover,
                    "auto_revert": True,
                },
            }

        self.lifs = [
            lif("cluster_mgmt", None, nodes[0], "e0M", "default-management", "10.0.0.10"),
            lif("nfs_lif1", "svm_nfs", nodes[0], "e0c", "default-data-files", "10.0.1.11"),
            lif("nfs_lif2", "svm_nfs", nodes[1], "e0c", "default-data-files", "10.0.1.12"),
        ]
        for n, node in enumerate(nodes, start=1):
            self.lifs.append(
                lif(f"{node}_mgmt", None, node, "e0M", "default-management", f"10.0.0.{10 + n}")
            )
            for side, port in (("a", "e0d"), ("b", "e0e")):
                self.lifs.append(
                    lif(
                        f"iscsi_n{n}_{side}",
                        "svm_san",
                        node,
                        port,
                        "default-data-blocks",
                        f"10.0.2.{10 * n + ord(side) - 96}",
                        "disabled",
                    )
                )
        self.fc_lifs, self.fc_logins, self.cifs_sessions = [], [], []
        self.snapmirror, self.events = [], []
        self.disks = [
            {
                "name": f"1.0.{i}",
                "node": {"name": nodes[i % 2]},
                "state": "spare" if i >= 22 else "present",
            }
            for i in range(24)
        ]
        self.autosupport = {"enabled": True}

    # --- builders -------------------------------------------------------------

    def add_aggregate(self, name: str, node: str, size: int, used: int) -> None:
        u = _uuid()
        self.aggregates[u] = {
            "uuid": u,
            "name": name,
            "state": "online",
            "node": {"name": node},
            "home_node": {"name": node},
            "space": {"block_storage": {"size": size, "used": used, "available": size - used}},
        }

    def aggregate(self, name: str) -> dict:
        found = [a for a in self.aggregates.values() if a["name"] == name]
        if not found:
            raise OntapError(404, f'entry doesn\'t exist. aggregate "{name}"', "2")
        return found[0]

    def charge(self, aggregate: dict, delta: int) -> None:
        space = aggregate["space"]["block_storage"]
        if delta > space["available"]:
            raise OntapError(400, f"Insufficient space in aggregate {aggregate['name']}", "917927")
        space["used"] += delta
        space["available"] -= delta

    def svm(self, name: str | None) -> dict:
        found = [s for s in self.svms.values() if s["name"] == name]
        if not found:
            raise OntapError(404, f'svm "{name}" not found', "2")
        return found[0]

    def add_volume(
        self, name, svm, aggregate, size, used=0, path=None, policy=None, root=False, charge=True
    ) -> dict:
        aggr = self.aggregate(aggregate)
        if charge:
            self.charge(aggr, size)
        u = _uuid()
        volume = {
            "uuid": u,
            "name": name,
            "state": "online",
            "svm": {"name": svm},
            "aggregates": [{"name": aggregate}],
            "is_svm_root": root,
            "style": "flexvol",
            "space": {"size": size, "used": used, "available": size - used},
            "nas": {"path": path or "", "export_policy": {"name": policy or "default"}},
        }
        self.volumes[u] = volume
        return volume

    def add_policy(self, svm: str, name: str, clients: list[str]) -> dict:
        policy = {
            "id": len(self.policies) + 1,
            "name": name,
            "svm": {"name": svm},
            "rules": [
                {
                    "clients": [{"match": c}],
                    "protocols": ["nfs"],
                    "ro_rule": ["sys"],
                    "rw_rule": ["sys"],
                    "superuser": ["sys"],
                }
                for c in clients
            ],
        }
        self.policies[str(policy["id"])] = policy
        return policy

    def add_lun(self, name: str, svm: str, size: int, os_type: str) -> dict:
        volume_name = name.split("/")[2] if name.startswith("/vol/") else None
        if not any(
            v["name"] == volume_name and v["svm"]["name"] == svm for v in self.volumes.values()
        ):
            raise OntapError(404, f'volume "{volume_name}" not found on SVM "{svm}"', "2")
        volume = next(v for v in self.volumes.values() if v["name"] == volume_name)
        if size > volume["space"]["size"]:
            raise OntapError(400, "The LUN size exceeds the size of the volume", "5374129")
        u = _uuid()
        lun = {
            "uuid": u,
            "name": name,
            "svm": {"name": svm},
            "os_type": os_type,
            "location": {"volume": {"name": volume_name}},
            "space": {"size": size},
            "status": {"state": "online"},
            # 12 characters; the host sees the LUN as naa.600a0980 + their hex
            "serial_number": "".join(secrets.choice(SERIAL_CHARS) for _ in range(12)),
        }
        self.luns[u] = lun
        return lun

    def add_igroup(self, name: str, svm: str, os_type: str, initiators: list[str]) -> dict:
        u = _uuid()
        group = {
            "uuid": u,
            "name": name,
            "svm": {"name": svm},
            "os_type": os_type,
            "protocol": "iscsi",
            "initiators": [{"name": i} for i in initiators],
        }
        self.igroups[u] = group
        return group

    def job(self, work) -> dict:
        """Run ``work`` now and report its outcome through an ONTAP job."""
        u = _uuid()
        failure = self.fail_next_job
        self.fail_next_job = None
        message = "success"
        state = "success"
        if failure:
            state, message = "failure", failure
        else:
            try:
                work()
            except OntapError as exc:
                state, message = "failure", exc.message
        self.jobs[u] = {"uuid": u, "state": state, "message": message, "polls": 0}
        return {"job": {"uuid": u, "_links": {"self": {"href": f"/api/cluster/jobs/{u}"}}}}

    # --- software update --------------------------------------------------------

    @property
    def version(self) -> str:
        return self.cluster["version"]["full"].split()[2].rstrip(":")

    def download(self, url: str) -> None:
        name = url.rstrip("/").rsplit("/", 1)[-1]
        version = PACKAGES.get(name)
        if version is None:
            raise OntapError(400, f"Failed to download {url}: HTTP 404 Not Found", "10551382")
        if not any(p["version"] == version for p in self.packages):
            self.packages.append(
                {"version": version, "create_time": dt.datetime.now(dt.UTC).isoformat()}
            )

    def validate(self, version: str) -> list[dict]:
        if not any(p["version"] == version for p in self.packages):
            raise OntapError(
                400, f'Package "{version}" is not in the package repository.', "10551324"
            )
        results = [MANUAL_CHECKS]
        if version_key(version) <= version_key(self.version):
            results.append(
                {
                    "update_check": "Version check",
                    "status": "error",
                    "issue": {"message": f"Cannot update from {self.version} to {version}."},
                    "action": {
                        "message": "Choose a later version; reverting is a separate procedure."
                    },
                }
            )
        if self.validation_error:
            results.append(
                {
                    "update_check": "Aggregate status",
                    "status": "error",
                    "issue": {"message": self.validation_error},
                    "action": {"message": "Fix the issue and run the checks again."},
                }
            )
        return results

    def start_update(self, version: str) -> None:
        if self.update and self.update["state"] in (
            "in_progress",
            "paused_by_user",
            "paused_on_error",
        ):
            raise OntapError(409, "An update is already in progress.", "10551371")
        results = self.validate(version)
        if any(r["status"] == "error" for r in results):
            raise OntapError(
                400,
                "Validation failed: "
                + "; ".join(r["issue"]["message"] for r in results if r["status"] == "error"),
                "10551331",
            )
        self.update = {
            "target": version,
            "started": time.monotonic(),
            "state": "in_progress",
            "results": results,
            "error": None,
        }

    def software(self) -> dict:
        """GET /api/cluster/software, advancing the update by the time elapsed."""
        u = self.update
        details, status = [], []
        if u and u["state"] == "in_progress":
            done = int((time.monotonic() - u["started"]) / self.seconds_per_node)
            for number, node in enumerate(self.nodes, start=1):
                if number <= done and node["version"]["full"].split()[2].rstrip(":") != u["target"]:
                    if self.fail_update_on_node == number:
                        u["state"] = "paused_on_error"
                        u["error"] = (
                            f"Node {node['name']}: the takeover was vetoed by the partner "
                            "(disk inventory mismatch)."
                        )
                        break
                    node["version"] = release(u["target"])
            if u["state"] == "in_progress" and all(
                n["version"]["full"].split()[2].rstrip(":") == u["target"] for n in self.nodes
            ):
                u["state"] = "completed"
                self.cluster["version"] = release(u["target"])
        if u:
            for node in self.nodes:
                current = node["version"]["full"].split()[2].rstrip(":")
                details.append(
                    {
                        "node": {"name": node["name"]},
                        "phase": "Data ONTAP updates",
                        "state": "completed"
                        if current == u["target"]
                        else ("failed" if u["state"] == "paused_on_error" else "in_progress"),
                    }
                )
            if u["error"]:
                status.append(
                    {"name": "do-update", "state": "failed", "issue": [{"message": u["error"]}]}
                )
        return {
            "version": self.version,
            "pending_version": u["target"] if u and u["state"] != "completed" else None,
            "state": u["state"] if u else "completed",
            "nodes": [
                {"name": n["name"], "version": n["version"]["full"].split()[2].rstrip(":")}
                for n in self.nodes
            ],
            "update_details": details,
            "status_details": status,
            "validation_results": self.last_validation,
        }

    def degrade(self) -> None:
        """Problems the update readiness checks find (``--scenario degraded``)."""
        self.iscsi_sessions = [
            s
            for s in self.iscsi_sessions
            if not s["connections"][0]["interface"]["name"].startswith("iscsi_n2")
        ]
        lif = next(x for x in self.lifs if x["name"] == "nfs_lif2")
        lif["location"].update(is_home=False, node={"name": self.nodes[0]["name"]})
        self.cifs_sessions = [
            {
                "svm": {"name": "svm_nfs"},
                "client_ip": "10.1.1.25",
                "continuous_availability": "unavailable",
            }
        ]
        self.disks[5]["state"] = "broken"

    def lun_node(self, lun: dict) -> str | None:
        volume = next(
            (
                v
                for v in self.volumes.values()
                if v["name"] == lun["location"]["volume"]["name"]
                and v["svm"]["name"] == lun["svm"]["name"]
            ),
            None,
        )
        if volume is None:
            return None
        return self.aggregate(volume["aggregates"][0]["name"])["node"]["name"]

    def lun_records(self) -> list[dict]:
        out = []
        for lun in self.luns.values():
            maps = [
                {"igroup": {"name": m["igroup"]["name"], "uuid": m["igroup"]["uuid"]}}
                for m in self.maps
                if m["lun"]["uuid"] == lun["uuid"]
            ]
            out.append({**lun, "lun_maps": maps})
        return out


def _filters(request: Request) -> dict[str, str]:
    skip = {"fields", "max_records", "start", "return_records", "return_timeout"}
    return {k: v for k, v in request.query_params.items() if k not in skip}


def _collection(state: State, request: Request, records: list[dict]) -> dict:
    wanted = _filters(request)

    def match(value: Any, query: str) -> bool:
        if query.startswith(">"):
            return value is not None and str(value) > query[1:]
        return str(value) in query.split("|")

    rows = [r for r in records if all(match(_get(r, k), v) for k, v in wanted.items())]
    start = int(request.query_params.get("start", 0))
    size = min(int(request.query_params.get("max_records", 10_000)), state.page_size)
    page = rows[start : start + size]
    body: dict[str, Any] = {"records": page, "num_records": len(page)}
    if start + size < len(rows):
        query = {k: v for k, v in request.query_params.items() if k != "start"}
        query["start"] = str(start + size)
        body["_links"] = {"next": {"href": f"{request.url.path}?{urlencode(query)}"}}
    return body


def _reader(state: State, attr: str):
    async def read(request: Request):
        return _collection(state, request, getattr(state, attr))

    return read


def build_app(state: State) -> FastAPI:
    app = FastAPI()

    @app.exception_handler(OntapError)
    async def _error(_: Request, exc: OntapError) -> JSONResponse:
        return JSONResponse({"error": {"message": exc.message, "code": exc.code}}, exc.status)

    @app.middleware("http")
    async def _auth(request: Request, call_next):
        import base64

        header = request.headers.get("authorization", "")
        expected = "Basic " + base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
        if not secrets.compare_digest(header, expected):
            return JSONResponse(
                {"error": {"message": "not authorized for that command", "code": "6"}}, 401
            )
        if request.method != "GET":
            state.requests.append(f"{request.method} {request.url.path}")
        return await call_next(request)

    @app.get("/api/cluster")
    async def cluster():
        return state.cluster

    @app.get("/api/cluster/nodes")
    async def nodes(request: Request):
        return _collection(state, request, state.nodes)

    @app.get("/api/cluster/software")
    async def software():
        return state.software()

    @app.patch("/api/cluster/software", status_code=202)
    async def patch_software(request: Request):
        action = request.query_params.get("action")
        if action:
            u = state.update
            if not u or u["state"] not in ("in_progress", "paused_by_user", "paused_on_error"):
                raise OntapError(400, "No update is in progress.", "10551373")
            if action == "pause":
                state.software()  # bring the nodes up to date first
                u["state"] = "paused_by_user"
            elif action == "resume":
                u["state"], u["error"] = "in_progress", None
                u["started"] = time.monotonic()
            elif action == "cancel":
                u["state"] = "canceled"
            return {}
        body = await request.json()
        version = body.get("version")
        if request.query_params.get("validate_only") == "true":

            def check():
                state.last_validation = state.validate(version)

            return state.job(check)
        return state.job(lambda: state.start_update(version))

    @app.get("/api/cluster/software/packages")
    async def packages(request: Request):
        return _collection(state, request, state.packages)

    @app.post("/api/cluster/software/download", status_code=202)
    async def download(request: Request):
        body = await request.json()
        return state.job(lambda: state.download(body.get("url", "")))

    @app.get("/api/cluster/jobs/{uuid}")
    async def job(uuid: str):
        job = state.jobs.get(uuid)
        if job is None:
            raise OntapError(404, "job not found", "4")
        job["polls"] += 1
        if job["polls"] == 1:
            return {"uuid": uuid, "state": "running", "message": "Job is running"}
        return {"uuid": uuid, "state": job["state"], "message": job["message"]}

    @app.get("/api/storage/aggregates")
    async def aggregates(request: Request):
        return _collection(state, request, list(state.aggregates.values()))

    @app.get("/api/svm/svms")
    async def svms(request: Request):
        return _collection(state, request, list(state.svms.values()))

    @app.get("/api/storage/volumes")
    async def volumes(request: Request):
        return _collection(state, request, list(state.volumes.values()))

    @app.post("/api/storage/volumes", status_code=202)
    async def create_volume(request: Request):
        body = await request.json()
        svm = state.svm(_get(body, "svm.name"))
        aggregate = _get(body, "aggregates.name")
        state.aggregate(aggregate)  # 404 before the job
        name = body["name"]

        def work():
            if any(
                v["name"] == name and v["svm"]["name"] == svm["name"]
                for v in state.volumes.values()
            ):
                raise OntapError(409, f'Duplicate volume name "{name}".')
            state.add_volume(
                name,
                svm["name"],
                aggregate,
                int(body["size"]),
                path=_get(body, "nas.path"),
                policy=_get(body, "nas.export_policy.name"),
            )

        return state.job(work)

    def _volume(uuid: str) -> dict:
        volume = state.volumes.get(uuid)
        if volume is None:
            raise OntapError(404, f'volume "{uuid}" not found', "2")
        return volume

    @app.patch("/api/storage/volumes/{uuid}", status_code=202)
    async def patch_volume(uuid: str, request: Request):
        body = await request.json()
        volume = _volume(uuid)

        def work():
            if "size" in body:
                new = int(body["size"])
                if new < volume["space"]["used"]:
                    raise OntapError(400, "New volume size is smaller than the used space")
                state.charge(
                    state.aggregate(volume["aggregates"][0]["name"]), new - volume["space"]["size"]
                )
                volume["space"].update(size=new, available=new - volume["space"]["used"])
            if "state" in body:
                volume["state"] = body["state"]
            if _get(body, "nas.path") is not None:
                volume["nas"]["path"] = body["nas"]["path"]

        return state.job(work)

    @app.delete("/api/storage/volumes/{uuid}", status_code=202)
    async def delete_volume(uuid: str):
        volume = _volume(uuid)

        def work():
            if volume["state"] != "offline":
                raise OntapError(400, f'Volume "{volume["name"]}" must be offline to be deleted.')
            if volume["nas"]["path"]:
                raise OntapError(400, f'Volume "{volume["name"]}" is mounted; unmount it first.')
            if any(
                lun["location"]["volume"]["name"] == volume["name"] for lun in state.luns.values()
            ):
                raise OntapError(400, f'Volume "{volume["name"]}" contains LUNs.')
            state.charge(state.aggregate(volume["aggregates"][0]["name"]), -volume["space"]["size"])
            del state.volumes[uuid]

        return state.job(work)

    @app.get("/api/storage/luns")
    async def luns(request: Request):
        return _collection(state, request, state.lun_records())

    @app.post("/api/storage/luns", status_code=201)
    async def create_lun(request: Request):
        body = await request.json()
        state.svm(_get(body, "svm.name"))
        lun = state.add_lun(
            body["name"],
            body["svm"]["name"],
            int(_get(body, "space.size")),
            body.get("os_type", "linux"),
        )
        return {"records": [lun], "num_records": 1}

    @app.delete("/api/storage/luns/{uuid}")
    async def delete_lun(uuid: str):
        if uuid not in state.luns:
            raise OntapError(404, "LUN not found", "2")
        if any(m["lun"]["uuid"] == uuid for m in state.maps):
            raise OntapError(400, "The LUN is mapped; unmap it first.", "5374875")
        del state.luns[uuid]
        return {}

    @app.get("/api/protocols/nfs/export-policies")
    async def policies(request: Request):
        return _collection(state, request, list(state.policies.values()))

    @app.post("/api/protocols/nfs/export-policies", status_code=201)
    async def create_policy(request: Request):
        body = await request.json()
        state.svm(_get(body, "svm.name"))
        clients = [_get(r, "clients.match") for r in body.get("rules", [])]
        policy = state.add_policy(body["svm"]["name"], body["name"], clients)
        return {"records": [policy], "num_records": 1}

    @app.get("/api/protocols/san/igroups")
    async def igroups(request: Request):
        return _collection(state, request, list(state.igroups.values()))

    @app.post("/api/protocols/san/igroups", status_code=201)
    async def create_igroup(request: Request):
        body = await request.json()
        state.svm(_get(body, "svm.name"))
        group = state.add_igroup(
            body["name"],
            body["svm"]["name"],
            body.get("os_type", "linux"),
            [i["name"] for i in body.get("initiators", [])],
        )
        return {"records": [group], "num_records": 1}

    @app.delete("/api/protocols/san/igroups/{uuid}")
    async def delete_igroup(uuid: str):
        if any(m["igroup"]["uuid"] == uuid for m in state.maps):
            raise OntapError(400, "The igroup is mapped to LUNs.", "5374852")
        if state.igroups.pop(uuid, None) is None:
            raise OntapError(404, "igroup not found", "2")
        return {}

    @app.delete("/api/protocols/nfs/export-policies/{policy_id}")
    async def delete_policy(policy_id: str):
        policy = state.policies.get(policy_id)
        if policy is None:
            raise OntapError(404, "export policy not found", "2")
        if any(v["nas"]["export_policy"]["name"] == policy["name"] for v in state.volumes.values()):
            raise OntapError(400, "The export policy is in use by volumes.", "1703954")
        del state.policies[policy_id]
        return {}

    @app.get("/api/protocols/san/lun-maps")
    async def lun_maps(request: Request):
        rows = [
            {
                "svm": m["lun"]["svm"],
                "lun": {
                    "name": m["lun"]["name"],
                    "uuid": m["lun"]["uuid"],
                    "node": {"name": state.lun_node(m["lun"])},
                },
                "igroup": {"name": m["igroup"]["name"], "uuid": m["igroup"]["uuid"]},
            }
            for m in state.maps
        ]
        return _collection(state, request, rows)

    @app.post("/api/protocols/san/lun-maps", status_code=201)
    async def create_map(request: Request):
        body = await request.json()
        lun = next((x for x in state.luns.values() if x["name"] == _get(body, "lun.name")), None)
        group = next(
            (g for g in state.igroups.values() if g["name"] == _get(body, "igroup.name")), None
        )
        if lun is None or group is None:
            raise OntapError(404, "LUN or igroup not found", "2")
        state.maps.append({"lun": lun, "igroup": group})
        return {}

    @app.delete("/api/protocols/san/lun-maps/{lun_uuid}/{igroup_uuid}")
    async def delete_map(lun_uuid: str, igroup_uuid: str):
        state.maps = [
            m
            for m in state.maps
            if not (m["lun"]["uuid"] == lun_uuid and m["igroup"]["uuid"] == igroup_uuid)
        ]
        return {}

    for path, attr in (
        ("/api/network/ip/interfaces", "lifs"),
        ("/api/network/fc/interfaces", "fc_lifs"),
        ("/api/network/ethernet/ports", "ports"),
        ("/api/protocols/san/iscsi/sessions", "iscsi_sessions"),
        ("/api/network/fc/logins", "fc_logins"),
        ("/api/storage/disks", "disks"),
        ("/api/protocols/cifs/sessions", "cifs_sessions"),
        ("/api/snapmirror/relationships", "snapmirror"),
        ("/api/support/ems/events", "events"),
    ):
        app.add_api_route(path, _reader(state, attr), methods=["GET"])

    @app.get("/api/support/autosupport")
    async def autosupport():
        return state.autosupport

    return app


def self_signed(folder: Path) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ontap-sim")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = folder / "key.pem", folder / "cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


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
    key, cert = self_signed(Path(tempfile.mkdtemp(prefix="ontapsim-")))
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
            raise RuntimeError("the ONTAP simulator did not start")
        time.sleep(0.05)
    return Running(state, port, server, thread)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument(
        "--seconds-per-node", type=float, default=5, help="duration of the update of one node"
    )
    parser.add_argument(
        "--scenario",
        choices=("healthy", "degraded"),
        default="healthy",
        help="degraded: problems for the update readiness checks (single-node SAN paths...)",
    )
    args = parser.parse_args()
    running = start(args.host, args.port)
    running.state.seconds_per_node = args.seconds_per_node
    if args.scenario == "degraded":
        running.state.degrade()
    print(f"ONTAP simulator listening on https://{args.host}:{running.port}", flush=True)
    running.thread.join()
