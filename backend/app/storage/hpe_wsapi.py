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

from typing import Any

from app.compute.base import norm_wwn
from app.plugins.base import DiscoveryResult, HealthSensorInfo, InventoryItemInfo
from app.storage.base import (
    LunInfo,
    PoolInfo,
    StorageError,
    StorageInventory,
    SvmInfo,
    VolumeInfo,
)
from app.storage.hpe_common import HpeRestClient, mib

VOLUME_STATE = {1: "online", 2: "degraded", 3: "failed", 4: "unknown"}
CPG_STATE = {1: "online", 2: "degraded", 3: "failed"}
SNAPSHOT = 3  # copyType: virtual copy
PORT_READY = 4  # linkState
PORT_TARGET = 2  # mode
FC, ISCSI, FCOE = 1, 2, 3  # protocol
HOST_PORT = (1, 8, 9)  # type: host, iSCSI, CNA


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
            used = sum(
                (c.get(k) or {}).get("usedMiB") or 0 for k in ("UsrUsage", "SAUsage", "SDUsage")
            )
            used_bytes = mib(used)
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
