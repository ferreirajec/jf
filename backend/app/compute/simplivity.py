"""HPE SimpliVity federations through the REST API of an OmniStack Virtual Controller (OVC).

Any OVC of the federation answers for all of it. Read only; field names as in HPE's own
SimpliVity SDKs (github.com/HewlettPackard/simplivity-python, simplivity-go) and the
HPESimpliVity PowerShell module:

- POST /api/oauth/token, HTTP Basic "simplivity:" (no password), form body
  grant_type=password, username, password: ``access_token`` (Bearer).
- GET /api/version: ``SVTFS_Version`` and ``REST_API_Version``.
- GET /api/omnistack_clusters, /api/hosts, /api/datastores (``show_optional_fields=true``
  for the capacity fields), paged with ``limit`` and ``offset`` up to ``count``.
- GET /api/hosts/{id}/hardware: serial number, RAID controller, battery and disks.

Credentials: the account the OVC accepts (on VMware, a vCenter user; on HPE VM Essentials
and Hyper-V, the OVC's own administrator).
"""

from __future__ import annotations

import httpx

from app.compute.base import ComputeError
from app.compute.hci import HciCluster, HciDatastore, HciHost, HciInventory, lowest_version
from app.plugins.base import DiscoveryResult

PAGE = 500


class SimplivityDriver:
    platform = "hpe_simplivity"
    vendor = "HPE"

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        verify_tls: bool = True,
        timeout: float = 30,
    ):
        self.host, self.port = host, port
        self.username, self._password = username, password
        netloc = f"[{host}]" if ":" in host else host
        base = f"https://{netloc}" + ("" if port == 443 else f":{port}")
        self._client = httpx.AsyncClient(
            base_url=base + "/api",
            verify=verify_tls,
            timeout=timeout,
            trust_env=False,
            headers={"Accept": "application/json"},
        )

    async def __aenter__(self) -> SimplivityDriver:
        try:
            await self.login()
        except BaseException:
            await self._client.aclose()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return await self._client.request(method, path, **kwargs)
        except httpx.ConnectError as exc:
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise ComputeError(
                    f"TLS certificate of {self.host} not trusted; install the CA or turn off "
                    "TLS verification for this device"
                ) from exc
            raise ComputeError(f"cannot reach {self.host}:{self.port}: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise ComputeError(f"no answer from {self.host}:{self.port}") from exc
        except httpx.HTTPError as exc:
            raise ComputeError(f"{self.host}:{self.port}: {exc}") from exc

    async def login(self) -> None:
        r = await self._send(
            "POST",
            "/oauth/token",
            auth=("simplivity", ""),
            data={
                "grant_type": "password",
                "username": self.username,
                "password": self._password,
            },
        )
        if r.status_code in (400, 401, 403):
            raise ComputeError("login refused: incorrect user name or password")
        if r.status_code != 200:
            raise ComputeError(f"login: HTTP {r.status_code} from {self.host}")
        try:
            token = r.json().get("access_token")
        except ValueError:
            token = None
        if not token:
            raise ComputeError(f"login: no access token from {self.host} (is it an OVC?)")
        self._client.headers["Authorization"] = f"Bearer {token}"

    async def get(self, path: str, **params) -> dict:
        r = await self._send("GET", path, params=params)
        if r.status_code == 401:
            raise ComputeError("the OVC refused the session token")
        if r.status_code == 403:
            raise ComputeError(f"permission denied for {path}")
        if r.status_code != 200:
            raise ComputeError(f"GET {path}: HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as exc:
            raise ComputeError(f"GET {path}: not JSON") from exc

    async def list(self, path: str, key: str) -> list[dict]:
        items: list[dict] = []
        while True:
            page = await self.get(path, show_optional_fields="true", limit=PAGE, offset=len(items))
            batch = page.get(key) or []
            items.extend(batch)
            total = page.get("count")
            if not batch or total is None or len(items) >= int(total):
                return items

    async def probe(self) -> str:
        """The login happened on entering the driver (connection test)."""
        try:
            version = await self.get("/version")
        except ComputeError:
            version = {}
        release = version.get("SVTFS_Version")
        return f"logged in, OmniStack {release}" if release else "logged in"

    async def collect(self) -> DiscoveryResult:
        try:
            version = await self.get("/version")
        except ComputeError:
            version = {}
        clusters = await self.list("/omnistack_clusters", "omnistack_clusters")
        hosts = await self.list("/hosts", "hosts")
        datastores = await self.list("/datastores", "datastores")
        hardware: dict[str, dict | str] = {}
        for h in hosts:
            try:
                hardware[h["id"]] = (await self.get(f"/hosts/{h['id']}/hardware")).get("host") or {}
            except ComputeError as exc:
                hardware[h["id"]] = str(exc)
        inventory = parse(version, clusters, hosts, datastores, hardware)
        return DiscoveryResult(
            sys_name=self.host,
            sys_description=f"HPE SimpliVity federation, {len(inventory.clusters)} cluster(s), "
            f"{len(inventory.hosts)} node(s)",
            vendor="HPE",
            model="SimpliVity",
            # The lowest OmniStack version, so firmware baselines apply to the federation.
            firmware_version=lowest_version(h.version for h in inventory.hosts)
            or inventory.svtfs_version,
            device_type="hypervisor",
            hci=inventory,
        )


def _int(value) -> int | None:
    try:
        return int(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _ratio(value) -> str | None:
    return str(value).strip() if value not in (None, "") else None


def _disks(hw: dict) -> list[dict]:
    seen: dict[str, dict] = {}
    for logical in hw.get("logical_drives") or ():
        for drive_set in logical.get("drive_sets") or ():
            for d in drive_set.get("physical_drives") or ():
                key = d.get("serial_number") or f"slot-{d.get('slot')}"
                life = d.get("life_remaining")
                try:
                    life = float(str(life).rstrip("%")) if life not in (None, "") else None
                except ValueError:
                    life = None
                seen[key] = {
                    "slot": d.get("slot"),
                    "serial_number": d.get("serial_number"),
                    "model": d.get("model_number"),
                    "firmware": d.get("firmware_revision"),
                    "status": d.get("status"),
                    "health": d.get("health"),
                    "capacity_bytes": _int(d.get("capacity")),
                    "life_remaining": life,
                    "media_type": d.get("media_type"),
                }
    return sorted(seen.values(), key=lambda d: (len(str(d["slot"])), str(d["slot"])))


def _status(value) -> str | None:
    if isinstance(value, dict):
        return value.get("status") or value.get("health")
    return value or None


def parse(
    version: dict,
    clusters: list[dict],
    hosts: list[dict],
    datastores: list[dict],
    hardware: dict[str, dict | str],
) -> HciInventory:
    inv = HciInventory(
        rest_api_version=version.get("REST_API_Version"),
        svtfs_version=version.get("SVTFS_Version"),
    )
    host_name = {h["id"]: h.get("name") for h in hosts}
    cluster_name = {c["id"]: c.get("name") for c in clusters}
    for c in clusters:
        inv.clusters.append(
            HciCluster(
                name=c.get("name"),
                ref=c.get("id"),
                datacenter=c.get("hypervisor_object_parent_name"),
                version=c.get("version"),
                hypervisor_type=c.get("hypervisor_type"),
                members=[host_name.get(m, m) for m in c.get("members") or ()],
                arbiter_address=c.get("arbiter_address") or None,
                arbiter_configured=c.get("arbiter_configured"),
                arbiter_required=c.get("arbiter_required"),
                arbiter_connected=c.get("arbiter_connected"),
                upgrade_state=c.get("upgrade_state"),
                allocated_bytes=_int(c.get("allocated_capacity")),
                used_bytes=_int(c.get("used_capacity")),
                free_bytes=_int(c.get("free_space")),
                stored_vm_data_bytes=_int(c.get("stored_virtual_machine_data")),
                capacity_savings_bytes=_int(c.get("capacity_savings")),
                efficiency_ratio=_ratio(c.get("efficiency_ratio")),
                deduplication_ratio=_ratio(c.get("deduplication_ratio")),
                compression_ratio=_ratio(c.get("compression_ratio")),
                time_zone=c.get("time_zone"),
            )
        )
    for h in hosts:
        hw = hardware.get(h["id"])
        hw_dict = hw if isinstance(hw, dict) else {}
        inv.hosts.append(
            HciHost(
                name=h.get("name"),
                ref=h.get("id"),
                cluster=cluster_name.get(h.get("omnistack_cluster_id")),
                model=h.get("model") or hw_dict.get("model_number"),
                version=h.get("version"),
                state=h.get("state"),
                upgrade_state=h.get("upgrade_state"),
                can_rollback=h.get("can_rollback"),
                current_feature_level=_int(h.get("current_feature_level")),
                potential_feature_level=_int(h.get("potential_feature_level")),
                management_ip=h.get("management_ip"),
                storage_ip=h.get("storage_ip"),
                federation_ip=h.get("federation_ip"),
                virtual_controller_name=h.get("virtual_controller_name"),
                hypervisor_management_system=h.get("hypervisor_management_system"),
                hypervisor_management_system_name=h.get("hypervisor_management_system_name"),
                compute_cluster_name=h.get("compute_cluster_name"),
                allocated_bytes=_int(h.get("allocated_capacity")),
                used_bytes=_int(h.get("used_capacity")),
                free_bytes=_int(h.get("free_space")),
                serial_number=hw_dict.get("serial_number"),
                manufacturer=hw_dict.get("manufacturer"),
                firmware_revision=hw_dict.get("firmware_revision"),
                hardware_status=hw_dict.get("status"),
                raid_status=_status(hw_dict.get("raid_card")),
                battery_status=_status(hw_dict.get("battery")),
                disks=_disks(hw_dict),
                hardware_error=hw[:500] if isinstance(hw, str) else None,
            )
        )
    for d in datastores:
        if d.get("deleted"):
            continue
        inv.datastores.append(
            HciDatastore(
                name=d.get("name"),
                ref=d.get("id"),
                cluster=d.get("omnistack_cluster_name")
                or cluster_name.get(d.get("omnistack_cluster_id")),
                size_bytes=_int(d.get("size")),
                policy=d.get("policy_name"),
                single_replica=d.get("single_replica"),
                mount_directory=d.get("mount_directory"),
            )
        )
    return inv
