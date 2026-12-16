"""HPE Alletra Storage MP B10000, HPE Alletra 9000, HPE Primera and HPE 3PAR StoreServ
(7000, 8000, 9000, 10000, 20000) through the Web Services API (WSAPI 1.x).

Read only. Endpoints and fields as in HPE's own client (``python-3parclient``):

- POST /api/v1/credentials {"user", "password"} -> {"key"}, sent in the
  ``X-HP3PAR-WSAPI-SessionKey`` header; DELETE /api/v1/credentials/{key} ends it.
- GET /api/v1/system: name, model, serial number, OS version, nodes (cluster / online);
  GET /api/v1/capacity: total and free capacity.
- GET /api/v1/cpgs (common provisioning groups: the pools), /api/v1/volumes (sizeMiB,
  userCPG, wwn, copyType), /api/v1/vluns (which hosts see which volume) and
  /api/v1/ports (FC WWPNs and iSCSI addresses of the host ports, by node:slot:port).

The WSAPI service listens on 443 on Alletra and Primera, and on 8080 on 3PAR (``startwsapi``
must have been run once). A host sees a volume as ``naa.<wwn>``.
"""

from __future__ import annotations

import re
from typing import Any

from app.compute.base import norm_wwn
from app.plugins.base import DiscoveryResult, HealthSensorInfo, InventoryItemInfo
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
from app.storage.hpe_common import HpeRestClient, initiator_list, mib, mib_of, thin_room

VOLUME_STATE = {1: "online", 2: "degraded", 3: "failed", 4: "unknown"}
CPG_STATE = {1: "online", 2: "degraded", 3: "failed"}
SNAPSHOT = 3  # copyType: virtual copy
PORT_READY = 4  # linkState
PORT_TARGET = 2  # mode
FC, ISCSI, FCOE = 1, 2, 3  # protocol
HOST_PORT = (1, 8, 9)  # type: host, iSCSI, CNA


GROW_VOLUME = 3  # PUT /volumes/{name} action
# Volume and host names: up to 31 letters, digits, '.', '-' and '_'.
VOLUME_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,31}$")


def dcm_host(volume: str) -> str:
    """The host DCM creates for initiators the array does not know yet."""
    return ("dcm-" + volume)[:31]


def fc_wwn(wwpn: str) -> str:
    """ "21:00:f4:e9:d4:a1:b2:c3" -> "2100F4E9D4A1B2C3", as the WSAPI takes WWNs."""
    return wwpn.replace(":", "").upper()


def model_name(model: str | None) -> str | None:
    """ "HPE_3PAR 8440" -> "3PAR 8440"; "HPE Alletra 9080" -> "Alletra 9080"."""
    if not model:
        return None
    for prefix in ("HPE_", "HPE ", "HP_", "HP "):
        if model.startswith(prefix):
            return model[len(prefix) :].replace("_", " ")
    return model


def system_volume(v: dict) -> bool:
    """The array's own volumes (admin, .srdata, .mgmtdata, .shared…) and snapshots."""
    name = v.get("name") or ""
    return v.get("copyType") == SNAPSHOT or name.startswith(".") or name == "admin"


def cpg_used(cpg: dict) -> int:
    """Bytes a CPG takes: user, snapshot admin and snapshot data space."""
    return (
        mib(sum((cpg.get(k) or {}).get("usedMiB") or 0 for k in ("UsrUsage", "SAUsage", "SDUsage")))
        or 0
    )


def wsapi_naa(wwn: str | None) -> str | None:
    return f"naa.{wwn.lower()}" if wwn else None


def nsp(pos: dict | None) -> str | None:
    if not pos:
        return None
    return f"{pos.get('node')}:{pos.get('slot')}:{pos.get('cardPort')}"


class WsapiDriver(HpeRestClient):
    platform = "hpe_alletra"
    vendor = "HPE"
    token_header = "X-HP3PAR-WSAPI-SessionKey"
    # Provisioning (see run): thin volumes, exported to hosts as VLUNs, grown only (the WSAPI
    # cannot shrink a volume).
    protocols = ("iscsi", "fc", "none")
    volume_name = VOLUME_NAME
    volume_name_hint = "letters, digits, '.', '-' and '_', up to 31"
    pool_term = "CPG"
    can_shrink = False

    async def login(self) -> None:
        body = await self.request(
            "POST", "/api/v1/credentials", json={"user": self.username, "password": self._password}
        )
        self.token = body.get("key")
        if not self.token:
            raise StorageError("the array gave no session key")

    async def logout(self) -> None:
        if self.token:
            await self.client.delete(
                f"/api/v1/credentials/{self.token}", headers={self.token_header: self.token}
            )

    def error_text(self, body: Any) -> str | None:
        if isinstance(body, dict) and body.get("desc"):
            return f"{body['desc']} (code {body.get('code')})"
        return None

    async def members(self, path: str) -> list[dict]:
        return (await self.request("GET", path)).get("members") or []

    async def optional(self, path: str) -> list[dict]:
        try:
            return await self.members(path)
        except StorageError:
            return []

    async def probe(self) -> str:
        """Log in and read the system name, model and version (connection test)."""
        system = await self.request("GET", "/api/v1/system")
        model = model_name(system.get("model")) or "array"
        return f"{system.get('name')}, HPE {model}, OS {system.get('systemVersion') or '?'}"

    async def collect(self) -> DiscoveryResult:
        system = await self.request("GET", "/api/v1/system")
        model = model_name(system.get("model"))
        version = system.get("systemVersion")
        nodes = sorted(system.get("clusterNodes") or range(system.get("totalNodes") or 0))
        online = set(system.get("onlineNodes") or nodes)
        result = DiscoveryResult(
            sys_name=system.get("name"),
            sys_description=f"HPE {model or 'array'} OS {version or '?'}",
            vendor=self.vendor,
            model=model,
            serial_number=system.get("serialNumber"),
            firmware_version=version,
            device_type="storage",
            inventory=[
                InventoryItemInfo(
                    category="chassis",
                    ent_index=1,
                    name=system.get("name"),
                    description=f"HPE {model or ''}".strip(),
                    model=model,
                    serial_number=system.get("serialNumber"),
                    software_rev=version,
                    manufacturer="HPE",
                    is_fru=False,
                ),
                *(
                    InventoryItemInfo(
                        category="module",
                        ent_index=2 + i,
                        parent_index=1,
                        name=f"node {n}",
                        description=f"controller node {n}"
                        + (" (master)" if n == system.get("masterNode") else ""),
                        software_rev=version,
                        manufacturer="HPE",
                        is_fru=True,
                    )
                    for i, n in enumerate(nodes)
                ),
            ],
            health=[
                HealthSensorInfo(
                    kind="other",
                    name=f"node {n}",
                    status="ok" if n in online else "critical",
                    source="wsapi",
                )
                for n in nodes
            ]
            or None,
        )
        result.storage = await self.inventory(system)
        return result

    # --- provisioning ------------------------------------------------------------------

    async def run(self, op: Operation, hooks: Hooks, dry_run: bool, max_usage: float) -> str:
        """Pre-checks, then the change unless it is a dry run. Returns a summary."""
        await hooks.step("pre-checks")
        system = await self.request("GET", "/api/v1/system")
        if op.svm != system.get("name"):
            raise StorageError(f"this array is {system.get('name')}, not {op.svm}")
        if op.kind == "create-volume":
            return await self._create(op, hooks, dry_run, max_usage)
        volume = await self.request("GET", f"/api/v1/volumes/{op.name}", missing_ok=True)
        if volume is None:
            raise StorageError(f"volume {op.name} does not exist")
        if system_volume(volume):
            raise StorageError(f"{op.name} is a snapshot or a volume of the array itself")
        if op.kind == "resize-volume":
            return await self._grow(op, volume, hooks, dry_run, max_usage)
        if op.kind == "delete-volume":
            return await self._delete(op, hooks, dry_run)
        raise StorageError(f"unknown operation {op.kind!r}")

    async def _room(self, max_usage: float) -> str:
        """CPGs draw on the system's free space: the limit applies to the whole system, as
        the CPGs' use over their use and that free space (what the Storage page shows)."""
        capacity = (await self.request("GET", "/api/v1/capacity")).get("allCapacity") or {}
        free = mib(capacity.get("freeMiB"))
        used = sum(cpg_used(c) for c in await self.members("/api/v1/cpgs"))
        total = used + free if free is not None else None
        return thin_room("the system", total, used, max_usage)

    async def _hosts_for(self, protocol: str, initiators: list[str]) -> tuple[list[str], list[str]]:
        """(existing hosts holding the initiators, initiators no host has yet)."""
        owner: dict[str, str] = {}
        for h in await self.members("/api/v1/hosts"):
            for path in h.get("FCPaths") or ():
                if path.get("wwn"):
                    owner[fc_wwn(path["wwn"])] = h["name"]
            for path in h.get("iSCSIPaths") or ():
                if path.get("name"):
                    owner[path["name"].lower()] = h["name"]
        hosts: list[str] = []
        unknown: list[str] = []
        for i in initiators:
            key = fc_wwn(i) if protocol == "fc" else i
            if key in owner:
                if owner[key] not in hosts:
                    hosts.append(owner[key])
            else:
                unknown.append(i)
        return hosts, unknown

    async def _create(self, op: Operation, hooks: Hooks, dry_run: bool, max_usage: float) -> str:
        assert op.size_bytes and op.pool
        if not VOLUME_NAME.match(op.name):
            raise StorageError(f"{op.name!r} is not a valid volume name (up to 31 characters)")
        if await self.request("GET", f"/api/v1/volumes/{op.name}", missing_ok=True):
            raise StorageError(f"volume {op.name} already exists")
        cpg = await self.request("GET", f"/api/v1/cpgs/{op.pool}", missing_ok=True)
        if cpg is None:
            raise StorageError(f"CPG {op.pool} does not exist")
        if CPG_STATE.get(cpg.get("state")) == "failed":
            raise StorageError(f"CPG {op.pool} is failed")
        room = await self._room(max_usage)
        hosts: list[str] = []
        new: list[str] = []
        if op.protocol != "none":
            hosts, new = await self._hosts_for(
                op.protocol, initiator_list(op.protocol, op.initiators)
            )
            if new and await self.request(
                "GET", f"/api/v1/hosts/{dcm_host(op.name)}", missing_ok=True
            ):
                raise StorageError(f"host {dcm_host(op.name)} already exists")
        await hooks.log(f"Pre-checks passed. {room}\n")
        plan = f"volume {op.name} ({gib(op.size_bytes)}) in CPG {op.pool}"
        targets = hosts + ([f"new host {dcm_host(op.name)} ({', '.join(new)})"] if new else [])
        if targets:
            plan += f", exported to {', '.join(targets)}"
        if dry_run:
            return f"pre-checks passed: would create {plan}; {room}"

        await hooks.check_cancel()
        await hooks.step("create volume")
        await self.request(
            "POST",
            "/api/v1/volumes",
            json={
                "name": op.name,
                "cpg": op.pool,
                "sizeMiB": mib_of(op.size_bytes),
                "tpvv": True,
                "comment": "created by DCM",
            },
        )
        if new:
            await hooks.step("create host")
            body: dict[str, Any] = {"name": dcm_host(op.name)}
            if op.protocol == "fc":
                body["FCWWNs"] = [fc_wwn(w) for w in new]
            else:
                body["iSCSINames"] = new
            await self.request("POST", "/api/v1/hosts", json=body)
            hosts.append(dcm_host(op.name))
        for host in hosts:
            await hooks.step("export volume")
            await self.request(
                "POST",
                "/api/v1/vluns",
                json={
                    "volumeName": op.name,
                    "hostname": host,
                    "lun": 0,
                    "autoLun": True,
                    "maxAutoLun": 0,
                },
            )
        return f"created {plan}"

    async def _grow(
        self, op: Operation, volume: dict, hooks: Hooks, dry_run: bool, max_usage: float
    ) -> str:
        assert op.size_bytes
        current = mib(volume.get("sizeMiB")) or 0
        if op.size_bytes == current:
            raise StorageError(f"volume {op.name} is already {gib(current)}")
        if op.size_bytes < current:
            raise StorageError(
                f"volume {op.name} is {gib(current)}: the WSAPI grows volumes but cannot "
                "shrink them"
            )
        room = await self._room(max_usage)
        await hooks.log(f"Pre-checks passed; {room}\n")
        plan = f"volume {op.name} from {gib(current)} to {gib(op.size_bytes)}"
        if dry_run:
            return f"pre-checks passed: would resize {plan}; {room}"
        await hooks.check_cancel()
        await hooks.step("resize volume")
        await self.request(
            "PUT",
            f"/api/v1/volumes/{op.name}",
            json={"action": GROW_VOLUME, "sizeMiB": mib_of(op.size_bytes) - mib_of(current)},
        )
        return f"resized {plan}"

    async def _delete(self, op: Operation, hooks: Hooks, dry_run: bool) -> str:
        snapshots = [
            v["name"] for v in await self.members("/api/v1/volumes") if v.get("copyOf") == op.name
        ]
        if snapshots:
            raise StorageError(
                f"volume {op.name} has {len(snapshots)} snapshot(s) ({', '.join(snapshots[:5])}); "
                "delete them on the array first"
            )
        vluns = [v for v in await self.members("/api/v1/vluns") if v.get("volumeName") == op.name]
        hosts = sorted({v.get("hostname") or "?" for v in vluns})
        extra = f", exported to {', '.join(hosts)}" if vluns else ""
        await hooks.log(f"Pre-checks passed: {op.name}{extra}\n")
        if dry_run:
            return f"pre-checks passed: would delete volume {op.name}{extra}"
        await hooks.check_cancel()
        for v in vluns:
            await hooks.step("unexport volume")
            vlun = f"{op.name},{v.get('lun')}"
            if v.get("hostname"):
                vlun += f",{v['hostname']}"
            if v.get("portPos"):
                vlun += f",{nsp(v['portPos'])}"
            await self.request("DELETE", f"/api/v1/vluns/{vlun}")
        await hooks.step("delete volume")
        await self.request("DELETE", f"/api/v1/volumes/{op.name}")
        await self._cleanup(op, hooks)
        return f"deleted volume {op.name}{extra}"

    async def _cleanup(self, op: Operation, hooks: Hooks) -> None:
        """Remove the host DCM created for the volume, when nothing else is exported to it."""
        name = dcm_host(op.name)
        if await self.request("GET", f"/api/v1/hosts/{name}", missing_ok=True) is None:
            return
        if not any(v.get("hostname") == name for v in await self.members("/api/v1/vluns")):
            await hooks.step("clean up")
            await self.request("DELETE", f"/api/v1/hosts/{name}")

    async def inventory(self, system: dict) -> StorageInventory:
        name = system.get("name") or self.host
        cpgs = await self.members("/api/v1/cpgs")
        volumes = await self.members("/api/v1/volumes")
        vluns = await self.optional("/api/v1/vluns")
        ports = await self.optional("/api/v1/ports")
        try:
            capacity = (await self.request("GET", "/api/v1/capacity")).get("allCapacity") or {}
        except StorageError:
            capacity = {}
        free = mib(capacity.get("freeMiB") if capacity else system.get("freeCapacityMiB"))

        inv = StorageInventory()
        for c in cpgs:
            used_bytes = cpg_used(c)
            # A CPG takes space from the system's free capacity as it grows: what it could
            # still take is that free space, shared by every CPG.
            inv.pools.append(
                PoolInfo(
                    name=c.get("name"),
                    uuid=c.get("uuid") or str(c.get("id")),
                    state=CPG_STATE.get(c.get("state"), "unknown"),
                    size_bytes=(used_bytes or 0) + (free or 0) if free is not None else None,
                    used_bytes=used_bytes,
                    available_bytes=free,
                )
            )

        hosts_of: dict[str, set[str]] = {}
        for v in vluns:
            if v.get("volumeName") and v.get("hostname"):
                hosts_of.setdefault(v["volumeName"], set()).add(v["hostname"])

        interfaces = _interfaces(ports)
        inv.svms.append(
            SvmInfo(
                name=name,
                uuid=str(system.get("id")) if system.get("id") is not None else None,
                state="running",
                protocols=sorted({p for i in interfaces for p in i["protocols"]}),
                interfaces=interfaces,
            )
        )
        for v in volumes:
            if system_volume(v):
                continue
            size = mib(v.get("sizeMiB"))
            used = mib((v.get("userSpace") or {}).get("usedMiB") or v.get("totalUsedMiB"))
            state = VOLUME_STATE.get(v.get("state"), "unknown")
            inv.volumes.append(
                VolumeInfo(
                    name=v.get("name"),
                    uuid=v.get("uuid") or str(v.get("id")),
                    state=state,
                    svm=name,
                    pool=v.get("userCPG"),
                    size_bytes=size,
                    used_bytes=used,
                    available_bytes=max(size - used, 0)
                    if size is not None and used is not None
                    else None,
                )
            )
            inv.luns.append(
                LunInfo(
                    name=v.get("name"),
                    uuid=v.get("uuid") or str(v.get("id")),
                    state=state,
                    svm=name,
                    volume=v.get("name"),
                    size_bytes=size,
                    serial_number=v.get("wwn"),
                    naa=wsapi_naa(v.get("wwn")),
                    igroups=sorted(hosts_of.get(v.get("name"), ())),
                )
            )
        return inv


def _interfaces(ports: list[dict]) -> list[dict]:
    """The host-facing target ports: FC (and FCoE) with their WWPN, iSCSI with their IP."""
    out = []
    for p in ports:
        if p.get("mode") not in (None, PORT_TARGET) or p.get("type") not in (None, *HOST_PORT):
            continue
        pos = p.get("portPos") or {}
        where = nsp(pos)
        common = {
            "name": p.get("label") or where,
            "node": f"node {pos.get('node')}" if pos else None,
            "port": where,
            "state": "up" if p.get("linkState") == PORT_READY else "down",
        }
        if p.get("protocol") in (FC, FCOE) and p.get("portWWN"):
            out.append(
                {
                    **common,
                    "kind": "fc",
                    "lif": False,
                    "wwpn": norm_wwn(p["portWWN"]),
                    "protocols": ["fcp"],
                }
            )
        elif p.get("protocol") == ISCSI and p.get("IPAddr") and p["IPAddr"] != "0.0.0.0":
            out.append({**common, "kind": "ip", "address": p["IPAddr"], "protocols": ["iscsi"]})
    return out
