"""NetApp ONTAP over its REST API (ONTAP 9.6 and later)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import httpx

from app.compute.base import norm_wwn
from app.plugins.base import DiscoveryResult, InventoryItemInfo
from app.storage.base import (
    Hooks,
    LunInfo,
    Operation,
    PoolInfo,
    StorageError,
    StorageInventory,
    SvmInfo,
    VolumeInfo,
    gib,
)

PROTOCOL_FLAGS = ("nfs", "cifs", "iscsi", "fcp", "nvme")
RELEASE = re.compile(r"Release\s+([\w.]+?):")


def release_of(version: dict | None) -> str | None:
    """ONTAP version with its patch level: "NetApp Release 9.14.1P3: …" -> "9.14.1P3"."""
    if not version:
        return None
    match = RELEASE.search(version.get("full") or "")
    if match:
        return match.group(1)
    parts = [
        str(version[k]) for k in ("generation", "major", "minor") if version.get(k) is not None
    ]
    return ".".join(parts) or None


def _get(data: dict, path: str, default: Any = None) -> Any:
    for key in path.split("."):
        if not isinstance(data, dict) or key not in data:
            return default
        data = data[key]
    return data


class OntapDriver:
    platform = "netapp_ontap"
    vendor = "NetApp"
    # Provisioning: volumes with an NFS export or an iSCSI LUN; resized up or down.
    protocols = ("nfs", "iscsi", "none")
    volume_name = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,199}$")
    volume_name_hint = "start with a letter or _ and use letters, digits and _"
    pool_term = "aggregate"
    can_shrink = True
    job_poll_seconds = 1.0
    job_timeout_seconds = 600.0

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        verify_tls: bool = True,
        timeout: float = 30,
    ):
        netloc = f"[{host}]" if ":" in host else host
        self.client = httpx.AsyncClient(
            base_url=f"https://{netloc}:{port}",
            auth=(username, password),
            verify=verify_tls,
            timeout=timeout,
            headers={"Accept": "application/json"},
        )
        self.hooks: Hooks | None = None

    async def aclose(self) -> None:
        await self.client.aclose()

    async def __aenter__(self) -> OntapDriver:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- HTTP ---------------------------------------------------------------------

    async def _log(self, text: str) -> None:
        if self.hooks:
            await self.hooks.log(text)

    async def request(self, method: str, path: str, **kwargs: Any) -> dict:
        try:
            response = await self.client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise StorageError(f"{type(exc).__name__}: {exc or 'no answer'}") from None
        if method != "GET":
            body = kwargs.get("json")
            payload = f" {json.dumps(body)}" if body else ""
            await self._log(
                f"[{time.strftime('%H:%M:%S')}] {method} {path}{payload} → {response.status_code}\n"
            )
        if response.status_code == 401:
            raise StorageError("the API refused the login (401): check the credential")
        if response.status_code >= 400:
            try:
                error = response.json().get("error", {})
                message = error.get("message") or response.text
            except ValueError:
                message = response.text or response.reason_phrase
            raise StorageError(f"{method} {path}: {message} (HTTP {response.status_code})")
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            raise StorageError(f"{method} {path}: the answer is not JSON") from None

    async def records(self, path: str, fields: str, **params: Any) -> list[dict]:
        """All records of a collection, following the pages."""
        out: list[dict] = []
        url: str | None = path
        query: dict[str, Any] | None = {"fields": fields, "max_records": 1000, **params}
        while url:
            data = await self.request("GET", url, params=query)
            out.extend(data.get("records", []))
            url = _get(data, "_links.next.href")
            query = None  # the next link carries the query
        return out

    async def wait(self, response: dict, what: str, timeout: float | None = None) -> None:
        """Wait for the asynchronous job a POST/PATCH/DELETE answered with (HTTP 202)."""
        uuid = _get(response, "job.uuid")
        if not uuid:
            return
        deadline = time.monotonic() + (timeout or self.job_timeout_seconds)
        while True:
            job = await self.request(
                "GET", f"/api/cluster/jobs/{uuid}", params={"fields": "state,message,error"}
            )
            state = job.get("state")
            if state == "success":
                return
            if state == "failure":
                message = job.get("message") or _get(job, "error.message") or "no details"
                raise StorageError(f"{what}: {message}")
            if time.monotonic() > deadline:
                raise StorageError(f"{what}: the array job {uuid} did not finish in time")
            await asyncio.sleep(self.job_poll_seconds)

    # --- discovery ----------------------------------------------------------------

    async def probe(self) -> str:
        """Log in and read the cluster name and version (connection test)."""
        cluster = await self.request("GET", "/api/cluster", params={"fields": "name,version"})
        version = _get(cluster, "version", {})
        return f"cluster {cluster.get('name')}, ONTAP {version.get('full') or release_of(version)}"

    async def collect(self) -> DiscoveryResult:
        cluster = await self.request("GET", "/api/cluster", params={"fields": "name,uuid,version"})
        nodes = await self.records(
            "/api/cluster/nodes", "name,model,serial_number,uptime,state,version"
        )
        version = _get(cluster, "version", {})
        release = release_of(version)
        result = DiscoveryResult(
            sys_name=cluster.get("name"),
            sys_description=version.get("full"),
            vendor=self.vendor,
            model=nodes[0].get("model") if nodes else None,
            serial_number=nodes[0].get("serial_number") if nodes else None,
            firmware_version=release or None,
            uptime_seconds=nodes[0].get("uptime") if nodes else None,
            device_type="storage",
            inventory=[
                InventoryItemInfo(
                    category="chassis",
                    ent_index=number,
                    name=n.get("name"),
                    description=f"{self.vendor} {n.get('model') or ''} node".strip(),
                    model=n.get("model"),
                    serial_number=n.get("serial_number"),
                    software_rev=release_of(n.get("version")) or release,
                    manufacturer=self.vendor,
                    is_fru=True,
                )
                for number, n in enumerate(nodes, start=1)
            ],
        )
        result.storage = await self.inventory()
        return result

    async def interfaces(self) -> dict[str, list[dict]]:
        """The SVMs' data LIFs (IP and FC): which address or WWPN serves which protocol,
        so hosts' iSCSI targets and the fabric logins can be traced to the array. A role
        without network read access gets none; the rest of the inventory still comes."""
        out: dict[str, list[dict]] = {}
        try:
            ip = await self.records(
                "/api/network/ip/interfaces",
                "name,svm.name,ip.address,service_policy.name,location.home_node.name,"
                "location.home_port.name,state",
            )
            fc = await self.records(
                "/api/network/fc/interfaces",
                "name,svm.name,wwpn,location.home_node.name,location.home_port.name,state",
            )
        except StorageError:
            return out
        for lif in ip:
            svm = _get(lif, "svm.name")
            if not svm:
                continue  # cluster and node management
            policy = (_get(lif, "service_policy.name") or "").lower()
            protocols = (
                ["iscsi"]
                if "block" in policy or "iscsi" in policy
                else ["nfs", "cifs"]
                if "file" in policy or "nfs" in policy
                else []
            )
            out.setdefault(svm, []).append(
                {
                    "name": lif.get("name"),
                    "kind": "ip",
                    "address": _get(lif, "ip.address"),
                    "wwpn": None,
                    "protocols": protocols,
                    "node": _get(lif, "location.home_node.name"),
                    "port": _get(lif, "location.home_port.name"),
                    "state": lif.get("state"),
                }
            )
        for lif in fc:
            svm = _get(lif, "svm.name")
            if not svm:
                continue
            out.setdefault(svm, []).append(
                {
                    "name": lif.get("name"),
                    "kind": "fc",
                    "address": None,
                    "wwpn": norm_wwn(lif.get("wwpn")),
                    "protocols": ["fcp"],
                    "node": _get(lif, "location.home_node.name"),
                    "port": _get(lif, "location.home_port.name"),
                    "state": lif.get("state"),
                }
            )
        return out

    async def inventory(self) -> StorageInventory:
        aggregates = await self.records(
            "/api/storage/aggregates",
            "name,uuid,state,node.name,space.block_storage.size,"
            "space.block_storage.used,space.block_storage.available",
        )
        svms = await self.records(
            "/api/svm/svms", "name,uuid,state," + ",".join(f"{p}.enabled" for p in PROTOCOL_FLAGS)
        )
        volumes = await self.records(
            "/api/storage/volumes",
            "name,uuid,state,svm.name,aggregates.name,space.size,space.used,space.available,"
            "nas.path,nas.export_policy.name,is_svm_root",
        )
        luns = await self.records(
            "/api/storage/luns",
            "name,uuid,svm.name,location.volume.name,space.size,os_type,status.state,"
            "serial_number,lun_maps.igroup.name",
        )
        interfaces = await self.interfaces()
        return StorageInventory(
            pools=[
                PoolInfo(
                    name=a["name"],
                    uuid=a.get("uuid"),
                    state=a.get("state"),
                    node=_get(a, "node.name"),
                    size_bytes=_get(a, "space.block_storage.size"),
                    used_bytes=_get(a, "space.block_storage.used"),
                    available_bytes=_get(a, "space.block_storage.available"),
                )
                for a in aggregates
            ],
            svms=[
                SvmInfo(
                    name=s["name"],
                    uuid=s.get("uuid"),
                    state=s.get("state"),
                    protocols=[p for p in PROTOCOL_FLAGS if _get(s, f"{p}.enabled")],
                    interfaces=interfaces.get(s["name"], []),
                )
                for s in svms
            ],
            volumes=[
                VolumeInfo(
                    name=v["name"],
                    uuid=v.get("uuid"),
                    state=v.get("state"),
                    svm=_get(v, "svm.name"),
                    pool=(_get(v, "aggregates") or [{}])[0].get("name"),
                    size_bytes=_get(v, "space.size"),
                    used_bytes=_get(v, "space.used"),
                    available_bytes=_get(v, "space.available"),
                    nas_path=_get(v, "nas.path") or None,
                    export_policy=_get(v, "nas.export_policy.name"),
                    is_svm_root=bool(v.get("is_svm_root")),
                )
                for v in volumes
            ],
            luns=[
                LunInfo(
                    name=lun["name"],
                    uuid=lun.get("uuid"),
                    state=_get(lun, "status.state"),
                    svm=_get(lun, "svm.name"),
                    volume=_get(lun, "location.volume.name"),
                    size_bytes=_get(lun, "space.size"),
                    os_type=lun.get("os_type"),
                    serial_number=lun.get("serial_number"),
                    igroups=[_get(m, "igroup.name") for m in lun.get("lun_maps") or []],
                )
                for lun in luns
            ],
        )

    # --- provisioning -------------------------------------------------------------

    async def _one(self, path: str, fields: str, **params: Any) -> dict | None:
        found = await self.records(path, fields, **params)
        return found[0] if found else None

    async def _svm(self, op: Operation, protocol: str | None) -> dict:
        svm = await self._one(
            "/api/svm/svms",
            "name,state," + ",".join(f"{p}.enabled" for p in PROTOCOL_FLAGS),
            name=op.svm,
        )
        if svm is None:
            raise StorageError(f"SVM {op.svm} does not exist")
        if svm.get("state") not in (None, "running"):
            raise StorageError(f"SVM {op.svm} is {svm.get('state')}")
        if protocol and protocol != "none" and not _get(svm, f"{protocol}.enabled"):
            raise StorageError(f"{protocol.upper()} is not enabled on SVM {op.svm}")
        return svm

    async def _volume(self, op: Operation) -> dict | None:
        return await self._one(
            "/api/storage/volumes",
            "name,uuid,state,aggregates.name,space.size,space.used,nas.path,is_svm_root",
            name=op.name,
            **{"svm.name": op.svm},
        )

    async def _pool_room(self, pool_name: str, extra: int, max_usage: float) -> str:
        pool = await self._one(
            "/api/storage/aggregates",
            "name,state,space.block_storage.size,space.block_storage.available",
            name=pool_name,
        )
        if pool is None:
            raise StorageError(f"aggregate {pool_name} does not exist")
        if pool.get("state") not in (None, "online"):
            raise StorageError(f"aggregate {pool_name} is {pool.get('state')}")
        size = _get(pool, "space.block_storage.size") or 0
        available = _get(pool, "space.block_storage.available") or 0
        if extra > available:
            raise StorageError(
                f"aggregate {pool_name} has {gib(available)} free, {gib(extra)} needed"
            )
        after = (size - available + extra) / size * 100 if size else 0
        if after > max_usage:
            raise StorageError(
                f"aggregate {pool_name} would be {after:.0f}% full (limit {max_usage:.0f}%)"
            )
        return f"{pool_name}: {gib(available)} free → {gib(available - extra)} ({after:.0f}% used)"

    async def run(self, op: Operation, hooks: Hooks, dry_run: bool, max_usage: float) -> str:
        """Pre-checks, then the change unless it is a dry run. Returns a summary."""
        self.hooks = hooks
        await hooks.step("pre-checks")
        if op.kind == "create-volume":
            return await self._create(op, hooks, dry_run, max_usage)
        if op.kind == "resize-volume":
            return await self._resize(op, hooks, dry_run, max_usage)
        if op.kind == "delete-volume":
            return await self._delete(op, hooks, dry_run)
        raise StorageError(f"unknown operation {op.kind!r}")

    async def _create(self, op: Operation, hooks: Hooks, dry_run: bool, max_usage: float) -> str:
        assert op.size_bytes and op.pool
        await self._svm(op, op.protocol)
        if await self._volume(op):
            raise StorageError(f"volume {op.name} already exists on SVM {op.svm}")
        room = await self._pool_room(op.pool, op.size_bytes, max_usage)
        await hooks.log(f"Pre-checks passed. {room}\n")
        plan = f"volume {op.name} ({gib(op.size_bytes)}) on {op.svm}, {op.pool}"
        if op.protocol == "nfs":
            plan += f", NFS export /{op.name} for {', '.join(op.nfs_clients)}"
        elif op.protocol == "iscsi":
            plan += f", LUN of {gib(op.lun_size_bytes)} for {', '.join(op.initiators)}"
        if dry_run:
            return f"pre-checks passed: would create {plan}; {room}"

        await hooks.check_cancel()
        body: dict[str, Any] = {
            "name": op.name,
            "svm": {"name": op.svm},
            "aggregates": [{"name": op.pool}],
            "size": op.size_bytes,
        }
        if op.protocol == "nfs":
            policy = f"{op.name}_export"
            await hooks.step("export policy")
            existing = await self._one(
                "/api/protocols/nfs/export-policies", "name", name=policy, **{"svm.name": op.svm}
            )
            if existing is None:
                await self.request(
                    "POST",
                    "/api/protocols/nfs/export-policies",
                    json={
                        "name": policy,
                        "svm": {"name": op.svm},
                        "rules": [
                            {
                                "clients": [{"match": client}],
                                "protocols": ["nfs"],
                                "ro_rule": ["sys"],
                                "rw_rule": ["sys"],
                                "superuser": ["sys"],
                            }
                            for client in op.nfs_clients
                        ],
                    },
                )
            body["nas"] = {"path": f"/{op.name}", "export_policy": {"name": policy}}
        await hooks.step("create volume")
        await self.wait(
            await self.request("POST", "/api/storage/volumes", json=body),
            f"create volume {op.name}",
        )
        if op.protocol == "iscsi":
            await self._lun(op, hooks)
        return f"created {plan}"

    async def _lun(self, op: Operation, hooks: Hooks) -> None:
        lun = f"/vol/{op.name}/lun0"
        igroup = f"{op.name}_ig"
        await hooks.step("create LUN")
        await self.request(
            "POST",
            "/api/storage/luns",
            json={
                "name": lun,
                "svm": {"name": op.svm},
                "os_type": op.os_type,
                "space": {"size": op.lun_size_bytes},
            },
        )
        await hooks.step("map LUN")
        if (
            await self._one(
                "/api/protocols/san/igroups", "name", name=igroup, **{"svm.name": op.svm}
            )
            is None
        ):
            await self.request(
                "POST",
                "/api/protocols/san/igroups",
                json={
                    "name": igroup,
                    "svm": {"name": op.svm},
                    "os_type": op.os_type,
                    "protocol": "iscsi",
                    "initiators": [{"name": i} for i in op.initiators],
                },
            )
        await self.request(
            "POST",
            "/api/protocols/san/lun-maps",
            json={"svm": {"name": op.svm}, "lun": {"name": lun}, "igroup": {"name": igroup}},
        )

    async def _resize(self, op: Operation, hooks: Hooks, dry_run: bool, max_usage: float) -> str:
        assert op.size_bytes
        await self._svm(op, None)
        volume = await self._volume(op)
        if volume is None:
            raise StorageError(f"volume {op.name} does not exist on SVM {op.svm}")
        current = _get(volume, "space.size") or 0
        used = _get(volume, "space.used") or 0
        if op.size_bytes == current:
            raise StorageError(f"volume {op.name} is already {gib(current)}")
        if op.size_bytes < used:
            raise StorageError(
                f"volume {op.name} holds {gib(used)}; it cannot shrink to {gib(op.size_bytes)}"
            )
        room = ""
        if op.size_bytes > current:
            pool = (_get(volume, "aggregates") or [{}])[0].get("name")
            room = "; " + await self._pool_room(pool, op.size_bytes - current, max_usage)
        await hooks.log(f"Pre-checks passed{room}\n")
        plan = f"volume {op.name} from {gib(current)} to {gib(op.size_bytes)}"
        if dry_run:
            return f"pre-checks passed: would resize {plan}{room}"
        await hooks.check_cancel()
        await hooks.step("resize volume")
        await self.wait(
            await self.request(
                "PATCH", f"/api/storage/volumes/{volume['uuid']}", json={"size": op.size_bytes}
            ),
            f"resize volume {op.name}",
        )
        return f"resized {plan}"

    async def _delete(self, op: Operation, hooks: Hooks, dry_run: bool) -> str:
        await self._svm(op, None)
        volume = await self._volume(op)
        if volume is None:
            raise StorageError(f"volume {op.name} does not exist on SVM {op.svm}")
        if volume.get("is_svm_root"):
            raise StorageError(f"volume {op.name} is the root volume of SVM {op.svm}")
        luns = await self.records(
            "/api/storage/luns",
            "name,uuid,lun_maps.igroup.name",
            **{"svm.name": op.svm, "location.volume.name": op.name},
        )
        extra = f" and its {len(luns)} LUN(s)" if luns else ""
        await hooks.log(
            f"Pre-checks passed: {op.name} ({gib(_get(volume, 'space.size'))}){extra}\n"
        )
        if dry_run:
            return f"pre-checks passed: would delete volume {op.name}{extra}"
        await hooks.check_cancel()
        uuid = volume["uuid"]
        for lun in luns:
            await hooks.step("delete LUNs")
            for m in lun.get("lun_maps") or []:
                igroup = _get(m, "igroup.name")
                maps = await self.records(
                    "/api/protocols/san/lun-maps",
                    "lun.uuid,igroup.uuid",
                    **{"lun.name": lun["name"], "igroup.name": igroup},
                )
                for row in maps:
                    lun_uuid, igroup_uuid = _get(row, "lun.uuid"), _get(row, "igroup.uuid")
                    await self.request(
                        "DELETE", f"/api/protocols/san/lun-maps/{lun_uuid}/{igroup_uuid}"
                    )
            await self.request("DELETE", f"/api/storage/luns/{lun['uuid']}")
        await hooks.step("delete volume")
        if _get(volume, "nas.path"):
            await self.wait(
                await self.request(
                    "PATCH", f"/api/storage/volumes/{uuid}", json={"nas": {"path": ""}}
                ),
                f"unmount volume {op.name}",
            )
        if volume.get("state") != "offline":
            await self.wait(
                await self.request(
                    "PATCH", f"/api/storage/volumes/{uuid}", json={"state": "offline"}
                ),
                f"take volume {op.name} offline",
            )
        await self.wait(
            await self.request("DELETE", f"/api/storage/volumes/{uuid}"), f"delete volume {op.name}"
        )
        await self._cleanup(op, hooks)
        return f"deleted volume {op.name}{extra}"

    async def _cleanup(self, op: Operation, hooks: Hooks) -> None:
        """Remove the igroup and export policy this application created for the volume,
        when nothing else uses them."""
        igroup = await self._one(
            "/api/protocols/san/igroups", "name,uuid", name=f"{op.name}_ig", **{"svm.name": op.svm}
        )
        if igroup and not await self.records(
            "/api/protocols/san/lun-maps", "lun.name", **{"igroup.name": igroup["name"]}
        ):
            await hooks.step("clean up")
            await self.request("DELETE", f"/api/protocols/san/igroups/{igroup['uuid']}")
        policy = await self._one(
            "/api/protocols/nfs/export-policies",
            "name,id",
            name=f"{op.name}_export",
            **{"svm.name": op.svm},
        )
        if policy and not await self.records(
            "/api/storage/volumes", "name", **{"nas.export_policy.name": policy["name"]}
        ):
            await hooks.step("clean up")
            await self.request("DELETE", f"/api/protocols/nfs/export-policies/{policy['id']}")
