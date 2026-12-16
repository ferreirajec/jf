"""HPE Alletra 5000 / 6000 and HPE Nimble Storage (AF, HF, CS and SF series) through the
NimbleOS REST API (NimbleOS 5.0 and later; port 5392).

Read only. Field names as in HPE's own SDK (``nimble-sdk``, nimbleclient.v1):

- POST /v1/tokens {"data": {"username", "password"}} -> data.session_token, sent in
  the ``X-Auth-Token`` header; DELETE /v1/tokens/{id} ends the session.
- GET /v1/{object}/detail?startRow=&endRow=: every list, paged (``totalRows``).
- groups (name, version, protocols), arrays (model, serial, capacity), controllers (A/B,
  state, power / fan / temperature status), shelves, pools, volumes (size in MiB,
  serial_number, access control records), initiator_groups, subnets (iSCSI discovery
  addresses), network_interfaces (data IPs) and fibre_channel_interfaces (WWPNs).

A group of arrays is one device: its pools, volumes and target ports are those of the
group. A host sees a Nimble volume as ``eui.<serial_number>``.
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
from app.storage.hpe_common import (
    HpeRestClient,
    in_subnet,
    initiator_list,
    mib,
    mib_of,
    thin_room,
)

PAGE = 1000
_STATUS = {"ok": "ok", "degraded": "warning", "failed": "critical", "critical": "critical"}


def family(model: str | None) -> str:
    """The product line of a model as the API reports it: Alletra 5000/6000 models are
    numbers (6030, 5010…), Nimble ones AF40, HF20, CS3000, SF300…"""
    m = (model or "").upper()
    if re.match(r"^(AL)?[56]\d{3}", m):
        return "Alletra " + ("6000" if m.lstrip("AL").startswith("6") else "5000")
    return "Nimble"


def short_version(version: str | None) -> str | None:
    """ "6.1.2.100-1027895-opt" -> "6.1.2.100"."""
    return version.split("-", 1)[0] if version else None


def model_text(array: dict) -> str:
    return array.get("extended_model") or array.get("model") or ""


def nimble_eui(serial: str | None) -> str | None:
    return f"eui.{serial.lower()}" if serial else None


# Volume names: up to 215 letters, digits, '-', '.' and ':', not starting with '-', '.', ':'.
VOLUME_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:-]{0,214}$")


def igroup_name(volume: str) -> str:
    """The initiator group DCM creates for a volume's hosts."""
    return f"{volume}-ig"


class NimbleDriver(HpeRestClient):
    platform = "hpe_nimble"
    vendor = "HPE"
    token_header = "X-Auth-Token"
    # Provisioning (see run): block volumes, thin, grown but never shrunk.
    protocols = ("iscsi", "fc", "none")
    volume_name = VOLUME_NAME
    volume_name_hint = "letters, digits, '-', '.' and ':' (not first), up to 215"
    pool_term = "pool"
    can_shrink = False

    async def login(self) -> None:
        body = await self.request(
            "POST",
            "/v1/tokens",
            json={"data": {"username": self.username, "password": self._password}},
        )
        data = body.get("data") or {}
        self.token = data.get("session_token")
        self._token_id = data.get("id")
        if not self.token:
            raise StorageError("the array gave no session token")

    async def logout(self) -> None:
        if self.token and getattr(self, "_token_id", None):
            await self.client.delete(
                f"/v1/tokens/{self._token_id}", headers={self.token_header: self.token}
            )

    def error_text(self, body: Any) -> str | None:
        messages = (body or {}).get("messages") if isinstance(body, dict) else None
        if messages:
            return "; ".join(m.get("text") or m.get("code") or "" for m in messages)
        return None

    async def list(self, obj: str, **filters: Any) -> list[dict]:
        """Every row of a list, page by page; ``filters`` are field = value queries."""
        out: list[dict] = []
        start = 0
        while True:
            body = await self.request(
                "GET",
                f"/v1/{obj}/detail",
                params={**filters, "startRow": start, "endRow": start + PAGE},
            )
            rows = body.get("data") or []
            out.extend(rows)
            total = body.get("totalRows")
            start += len(rows)
            if not rows or total is None or start >= total:
                return out

    async def optional(self, obj: str) -> list[dict]:
        """A list a read-only role may not see, or an older NimbleOS not have."""
        try:
            return await self.list(obj)
        except StorageError:
            return []

    async def probe(self) -> str:
        """Log in and read the group name and version (connection test)."""
        groups = await self.list("groups")
        group = groups[0] if groups else {}
        return f"group {group.get('name')}, NimbleOS {group.get('version_current') or '?'}"

    async def collect(self) -> DiscoveryResult:
        groups = await self.list("groups")
        group = groups[0] if groups else {}
        arrays = await self.list("arrays")
        controllers = await self.optional("controllers")
        shelves = await self.optional("shelves")
        leader = next((a for a in arrays if a.get("role") == "leader"), arrays[0] if arrays else {})
        model = leader.get("model")
        version = short_version(group.get("version_current") or leader.get("version"))
        result = DiscoveryResult(
            sys_name=group.get("name") or leader.get("name"),
            sys_description=f"HPE {family(model)} {model or ''} NimbleOS {version or ''}".strip(),
            vendor=self.vendor,
            model=f"{family(model)} {model}" if model else family(model),
            serial_number=leader.get("serial"),
            firmware_version=version,
            device_type="storage",
            inventory=_inventory(arrays, controllers, shelves, version),
            health=_health(controllers, shelves),
        )
        result.storage = await self.inventory(group, arrays)
        return result

    # --- provisioning ------------------------------------------------------------------

    async def run(self, op: Operation, hooks: Hooks, dry_run: bool, max_usage: float) -> str:
        """Pre-checks, then the change unless it is a dry run. Returns a summary."""
        await hooks.step("pre-checks")
        groups = await self.list("groups")
        group = groups[0] if groups else {}
        if op.svm != group.get("name"):
            raise StorageError(f"this array is group {group.get('name')}, not {op.svm}")
        if op.kind == "create-volume":
            return await self._create(op, group, hooks, dry_run, max_usage)
        volume = await self._volume(op.name)
        if volume is None:
            raise StorageError(f"volume {op.name} does not exist")
        if op.kind == "resize-volume":
            return await self._grow(op, volume, hooks, dry_run, max_usage)
        if op.kind == "delete-volume":
            return await self._delete(op, volume, hooks, dry_run)
        raise StorageError(f"unknown operation {op.kind!r}")

    async def _volume(self, name: str) -> dict | None:
        rows = await self.list("volumes", name=name)
        return rows[0] if rows else None

    async def _pool_room(self, name: str, max_usage: float) -> tuple[dict, str]:
        rows = await self.list("pools", name=name)
        if not rows:
            raise StorageError(f"pool {name} does not exist")
        pool = rows[0]
        return pool, thin_room(f"pool {name}", pool.get("capacity"), pool.get("usage"), max_usage)

    async def _create(
        self, op: Operation, group: dict, hooks: Hooks, dry_run: bool, max_usage: float
    ) -> str:
        assert op.size_bytes and op.pool
        if not VOLUME_NAME.match(op.name):
            raise StorageError(f"{op.name!r} is not a valid volume name")
        if await self._volume(op.name):
            raise StorageError(f"volume {op.name} already exists")
        pool, room = await self._pool_room(op.pool, max_usage)
        hosts: list[str] = []
        if op.protocol != "none":
            enabled = group.get("fc_enabled" if op.protocol == "fc" else "iscsi_enabled", True)
            if not enabled:
                raise StorageError(f"{op.protocol.upper()} is not enabled on group {op.svm}")
            hosts = initiator_list(op.protocol, op.initiators)
        await hooks.log(f"Pre-checks passed. {room}\n")
        plan = f"volume {op.name} ({gib(op.size_bytes)}) in pool {op.pool}"
        if hosts:
            plan += f", {op.protocol.upper()} access for {', '.join(hosts)}"
        if dry_run:
            return f"pre-checks passed: would create {plan}; {room}"

        await hooks.check_cancel()
        await hooks.step("create volume")
        body = await self.request(
            "POST",
            "/v1/volumes",
            json={
                "data": {
                    "name": op.name,
                    "size": mib_of(op.size_bytes),
                    "pool_id": pool.get("id"),
                    "description": "created by DCM",
                }
            },
        )
        vol_id = (body.get("data") or {}).get("id")
        if hosts:
            await hooks.step("map volume")
            igroup = await self._igroup(op, hosts)
            await self.request(
                "POST",
                "/v1/access_control_records",
                json={"data": {"vol_id": vol_id, "initiator_group_id": igroup["id"]}},
            )
        return f"created {plan}"

    async def _igroup(self, op: Operation, hosts: list[str]) -> dict:
        """The volume's initiator group: an existing one of the same name must hold the
        same initiators."""
        name = igroup_name(op.name)
        rows = await self.list("initiator_groups", name=name)
        if rows:
            have = {
                (i.get("iqn") or i.get("wwpn") or "").lower()
                for i in (rows[0].get("iscsi_initiators") or [])
                + (rows[0].get("fc_initiators") or [])
            }
            if have != set(hosts):
                raise StorageError(f"initiator group {name} exists with other initiators")
            return rows[0]
        data: dict[str, Any] = {
            "name": name,
            "description": f"hosts of volume {op.name}, created by DCM",
            "access_protocol": op.protocol,
        }
        if op.protocol == "fc":
            data["fc_initiators"] = [{"wwpn": w} for w in hosts]
        else:
            data["iscsi_initiators"] = [
                {"label": f"{op.name}-{n}", "iqn": iqn} for n, iqn in enumerate(hosts, 1)
            ]
        body = await self.request("POST", "/v1/initiator_groups", json={"data": data})
        return body.get("data") or {}

    async def _grow(
        self, op: Operation, volume: dict, hooks: Hooks, dry_run: bool, max_usage: float
    ) -> str:
        assert op.size_bytes
        current = mib(volume.get("size")) or 0
        if op.size_bytes == current:
            raise StorageError(f"volume {op.name} is already {gib(current)}")
        if op.size_bytes < current:
            raise StorageError(
                f"volume {op.name} is {gib(current)}: DCM grows volumes but never shrinks them"
            )
        _, room = await self._pool_room(volume.get("pool_name") or "", max_usage)
        await hooks.log(f"Pre-checks passed; {room}\n")
        plan = f"volume {op.name} from {gib(current)} to {gib(op.size_bytes)}"
        if dry_run:
            return f"pre-checks passed: would resize {plan}; {room}"
        await hooks.check_cancel()
        await hooks.step("resize volume")
        await self.request(
            "PUT", f"/v1/volumes/{volume['id']}", json={"data": {"size": mib_of(op.size_bytes)}}
        )
        return f"resized {plan}"

    async def _delete(self, op: Operation, volume: dict, hooks: Hooks, dry_run: bool) -> str:
        if volume.get("num_snaps"):
            raise StorageError(
                f"volume {op.name} has {volume['num_snaps']} snapshot(s); "
                "delete them on the array first"
            )
        acrs = await self.list("access_control_records", vol_id=volume["id"])
        groups = sorted({a.get("initiator_group_name") or "?" for a in acrs})
        extra = f", exported to {', '.join(groups)}" if acrs else ""
        await hooks.log(f"Pre-checks passed: {op.name} ({gib(mib(volume.get('size')))}){extra}\n")
        if dry_run:
            return f"pre-checks passed: would delete volume {op.name}{extra}"
        await hooks.check_cancel()
        if acrs:
            await hooks.step("unmap volume")
            for acr in acrs:
                await self.request("DELETE", f"/v1/access_control_records/{acr['id']}")
        await hooks.step("delete volume")
        if volume.get("online", True):
            await self.request(
                "PUT",
                f"/v1/volumes/{volume['id']}",
                json={"data": {"online": False, "force": True}},
            )
        await self.request("DELETE", f"/v1/volumes/{volume['id']}")
        await self._cleanup(op, hooks)
        return f"deleted volume {op.name}{extra}"

    async def _cleanup(self, op: Operation, hooks: Hooks) -> None:
        """Remove the initiator group DCM created for the volume, when nothing uses it."""
        for igroup in await self.list("initiator_groups", name=igroup_name(op.name)):
            if not await self.list("access_control_records", initiator_group_id=igroup["id"]):
                await hooks.step("clean up")
                await self.request("DELETE", f"/v1/initiator_groups/{igroup['id']}")

    async def inventory(self, group: dict, arrays: list[dict]) -> StorageInventory:
        pools = await self.list("pools")
        volumes = await self.list("volumes")
        subnets = await self.optional("subnets")
        nics = await self.optional("network_interfaces")
        fc = await self.optional("fibre_channel_interfaces")
        name = group.get("name") or (arrays[0].get("name") if arrays else "group")
        inv = StorageInventory()
        for p in pools:
            inv.pools.append(
                PoolInfo(
                    name=p.get("name"),
                    uuid=p.get("id"),
                    state="online",
                    node=", ".join(
                        a.get("arrayname") or a.get("name") or "" for a in p.get("array_list") or ()
                    )
                    or None,
                    size_bytes=p.get("capacity"),
                    used_bytes=p.get("usage"),
                    available_bytes=p.get("free_space"),
                )
            )
        protocols = []
        if group.get("iscsi_enabled", True) and subnets:
            protocols.append("iscsi")
        if group.get("fc_enabled") or fc:
            protocols.append("fcp")
        inv.svms.append(
            SvmInfo(
                name=name,
                uuid=group.get("id"),
                state="running",
                protocols=protocols,
                interfaces=_interfaces(subnets, nics, fc),
            )
        )
        for v in volumes:
            size = mib(v.get("size"))
            used = v.get("total_usage_bytes") or v.get("vol_usage_compressed_bytes")
            state = "online" if v.get("online") else "offline"
            inv.volumes.append(
                VolumeInfo(
                    name=v.get("name"),
                    uuid=v.get("id"),
                    state=state,
                    svm=name,
                    pool=v.get("pool_name"),
                    size_bytes=size,
                    used_bytes=used,
                    available_bytes=max(size - used, 0)
                    if size is not None and used is not None
                    else None,
                )
            )
            groups = sorted(
                {
                    r.get("initiator_group_name")
                    for r in v.get("access_control_records") or ()
                    if r.get("initiator_group_name")
                }
            )
            inv.luns.append(
                LunInfo(
                    name=v.get("name"),
                    uuid=v.get("id"),
                    state=state,
                    svm=name,
                    volume=v.get("name"),
                    size_bytes=size,
                    serial_number=v.get("serial_number"),
                    naa=nimble_eui(v.get("serial_number")),
                    igroups=groups,
                )
            )
        return inv


def _interfaces(subnets: list[dict], nics: list[dict], fc: list[dict]) -> list[dict]:
    """The group's target ports: the iSCSI discovery addresses and data IPs of the
    controllers, and the Fibre Channel ports with their WWPN."""
    out: list[dict] = []
    iscsi = [s for s in subnets if s.get("allow_iscsi") or "data" in (s.get("type") or "")]
    for s in iscsi:
        if s.get("discovery_ip"):
            out.append(
                {
                    "name": f"discovery {s.get('name')}",
                    "kind": "ip",
                    "address": s["discovery_ip"],
                    "protocols": ["iscsi"],
                    "node": None,
                    "port": None,
                    "state": "up",
                }
            )
    for n in nics:
        for entry in n.get("ip_list") or ():
            ip = entry.get("ip") if isinstance(entry, dict) else entry
            if not any(in_subnet(ip, s.get("network"), s.get("netmask")) for s in iscsi):
                continue
            out.append(
                {
                    "name": f"{n.get('controller_name')}:{n.get('name')}",
                    "kind": "ip",
                    "address": ip,
                    "protocols": ["iscsi"],
                    "node": f"ctrl {n.get('controller_name')}"
                    if n.get("controller_name")
                    else None,
                    "port": n.get("name"),
                    "state": "up" if (n.get("link_status") or "up") == "up" else "down",
                }
            )
    for p in fc:
        wwpn = norm_wwn(p.get("wwpn"))
        if not wwpn:
            continue
        link = (p.get("link_info") or {}).get("link_status")
        out.append(
            {
                "name": f"{p.get('controller_name')}:{p.get('name')}",
                "kind": "fc",
                "lif": False,
                "wwpn": wwpn,
                "protocols": ["fcp"],
                "node": f"ctrl {p.get('controller_name')}" if p.get("controller_name") else None,
                "port": p.get("name"),
                "state": "up" if p.get("online") and link in (None, "up") else "down",
            }
        )
    return out


def _inventory(
    arrays: list[dict], controllers: list[dict], shelves: list[dict], version: str | None
) -> list[InventoryItemInfo]:
    items: list[InventoryItemInfo] = []
    for a in arrays:
        items.append(
            InventoryItemInfo(
                category="chassis",
                ent_index=len(items) + 1,
                name=a.get("name"),
                description=f"HPE {family(a.get('model'))} {model_text(a)}".strip(),
                model=a.get("model"),
                serial_number=a.get("serial"),
                software_rev=short_version(a.get("version")) or version,
                manufacturer="HPE",
                is_fru=True,
            )
        )
    for c in controllers:
        items.append(
            InventoryItemInfo(
                category="module",
                ent_index=len(items) + 1,
                name=f"{c.get('array_name') or ''} controller {c.get('name')}".strip(),
                description=f"controller {c.get('name')} ({c.get('state') or '?'})",
                model=c.get("model"),
                serial_number=c.get("serial"),
                manufacturer="HPE",
                is_fru=True,
            )
        )
    for s in shelves:
        items.append(
            InventoryItemInfo(
                category="module",
                ent_index=len(items) + 1,
                name=f"{s.get('array_name') or ''} shelf {s.get('serial') or ''}".strip(),
                description=f"disk shelf {s.get('model_ext') or s.get('model') or ''}".strip(),
                model=s.get("model"),
                serial_number=s.get("serial"),
                manufacturer="HPE",
                is_fru=True,
            )
        )
    return items


def _health(controllers: list[dict], shelves: list[dict]) -> list[HealthSensorInfo] | None:
    if not controllers and not shelves:
        return None
    out = []
    for c in controllers:
        who = f"{c.get('array_name') or ''} ctrl {c.get('name')}".strip()
        for kind, key in (
            ("power-supply", "power_status"),
            ("fan", "fan_status"),
            ("temperature", "temperature_status"),
        ):
            if c.get(key):
                out.append(
                    HealthSensorInfo(
                        kind=kind,
                        name=f"{who} {kind}",
                        status=_STATUS.get(str(c[key]).lower(), "unknown"),
                        source="nimble-api",
                    )
                )
    for s in shelves:
        who = f"{s.get('array_name') or ''} shelf {s.get('serial') or ''}".strip()
        for kind, key in (
            ("power-supply", "psu_overall_status"),
            ("fan", "fan_overall_status"),
            ("temperature", "temp_overall_status"),
        ):
            if s.get(key):
                out.append(
                    HealthSensorInfo(
                        kind=kind,
                        name=f"{who} {kind}",
                        status=_STATUS.get(str(s[key]).lower(), "unknown"),
                        source="nimble-api",
                    )
                )
    return out
