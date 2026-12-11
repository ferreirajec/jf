"""Build the network map from the LLDP/CDP neighbour tables.

Nodes are inventory devices plus "external" neighbours that are not in the inventory.
A cable seen from both ends (A says B is on its port X, B says A is on its port Y) is
one link; parallel links between the same two nodes are grouped into one edge.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Device, DeviceNeighbor, TopologyPosition
from app.netnames import normalize_port, short_name


@dataclass
class Link:
    source_port: str | None
    target_port: str | None
    protocols: set[str]
    confirmed: bool = False  # seen from both ends


@dataclass
class Node:
    id: str
    kind: str  # device | external
    label: str
    device: Device | None = None
    management_ip: str | None = None
    platform: str | None = None
    description: str | None = None
    x: float | None = None
    y: float | None = None


@dataclass
class Edge:
    source: str
    target: str
    links: list[Link] = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"{self.source}|{self.target}"


@dataclass
class Topology:
    nodes: list[Node]
    edges: list[Edge]
    sites: list[str]


@dataclass
class _HalfLink:
    """One neighbour row: what one end of a cable reports."""

    a: str
    a_port: str | None
    b: str
    b_port: str | None
    protocol: str


def device_key(device_id: int) -> str:
    return f"device:{device_id}"


class _DeviceIndex:
    def __init__(self, devices: list[Device]):
        self.by_id = {d.id: d for d in devices}
        self.by_name: dict[str, int] = {}
        self.by_ip: dict[str, int] = {}
        for d in sorted(devices, key=lambda d: d.id):
            for name in (d.hostname, d.sys_name):
                key = short_name(name)
                if key:
                    self.by_name.setdefault(key, d.id)
            self.by_ip.setdefault(d.management_ip, d.id)

    def match(self, n: DeviceNeighbor) -> int | None:
        if n.remote_device_id in self.by_id and n.remote_device_id != n.device_id:
            return n.remote_device_id
        for candidate in (
            self.by_name.get(short_name(n.remote_system_name) or ""),
            self.by_ip.get(n.remote_management_ip or ""),
        ):
            # A loopback/lab IP shared with the device itself is not a neighbour.
            if candidate is not None and candidate != n.device_id:
                return candidate
        return None


def _external_key(n: DeviceNeighbor) -> str | None:
    ident = short_name(n.remote_system_name) or n.remote_management_ip or n.remote_chassis_id
    return f"external:{ident.lower()}" if ident else None


def _same_cable(x: _HalfLink, y: _HalfLink) -> bool:
    """y is the reverse of x when its ports match x's, as far as they are known."""
    if x.a != y.b or x.b != y.a:
        return False
    checks = [
        (normalize_port(x.a_port), normalize_port(y.b_port)),
        (normalize_port(x.b_port), normalize_port(y.a_port)),
    ]
    known = [(p, q) for p, q in checks if p and q]
    # Port ids can be MAC addresses on one side; one matching pair is enough.
    return any(p == q for p, q in known)


async def build_topology(
    db: AsyncSession, site: str | None = None, include_external: bool = True
) -> Topology:
    devices = list(await db.scalars(select(Device).order_by(Device.hostname)))
    index = _DeviceIndex(devices)
    neighbors = list(await db.scalars(select(DeviceNeighbor).order_by(DeviceNeighbor.id)))
    sites = sorted({d.site for d in devices if d.site})

    nodes: dict[str, Node] = {}

    def add_device(device: Device) -> str:
        key = device_key(device.id)
        if key not in nodes:
            nodes[key] = Node(
                id=key,
                kind="device",
                label=device.hostname,
                device=device,
                management_ip=device.management_ip,
            )
        return key

    in_scope = {d.id for d in devices if site is None or d.site == site}
    for d in devices:
        if d.id in in_scope:
            add_device(d)

    halves: list[_HalfLink] = []
    for n in neighbors:
        if n.device_id not in in_scope:
            # A neighbour row from outside the site still matters when it points in.
            remote = index.match(n)
            if remote is None or remote not in in_scope:
                continue
        a = add_device(index.by_id[n.device_id])
        remote_id = index.match(n)
        if remote_id is not None:
            b = add_device(index.by_id[remote_id])
        else:
            if not include_external:
                continue
            b = _external_key(n)
            if b is None:
                continue
            node = nodes.get(b)
            if node is None:
                node = nodes[b] = Node(
                    id=b, kind="external", label=n.remote_system_name or b.split(":", 1)[1]
                )
            node.management_ip = node.management_ip or n.remote_management_ip
            node.platform = node.platform or n.remote_platform
            node.description = node.description or n.remote_system_description
        halves.append(_HalfLink(a, n.local_port, b, n.remote_port, n.protocol))

    # Pair up the two ends of each cable, then group the cables by node pair.
    edges: dict[tuple[str, str], Edge] = {}
    used: set[int] = set()
    for i, x in enumerate(halves):
        if i in used:
            continue
        used.add(i)
        twin = next(
            (j for j in range(i + 1, len(halves)) if j not in used and _same_cable(x, halves[j])),
            None,
        )
        protocols = {x.protocol}
        if twin is not None:
            used.add(twin)
            protocols.add(halves[twin].protocol)
        a_port = x.a_port
        b_port = halves[twin].a_port if twin is not None else x.b_port
        source, target = sorted((x.a, x.b))
        if source != x.a:
            a_port, b_port = b_port, a_port
        edge = edges.setdefault((source, target), Edge(source, target))
        edge.links.append(Link(a_port, b_port, protocols, confirmed=twin is not None))

    positions = await db.scalars(
        select(TopologyPosition).where(TopologyPosition.key.in_(list(nodes)))
    )
    for p in positions:
        nodes[p.key].x, nodes[p.key].y = p.x, p.y

    return Topology(nodes=list(nodes.values()), edges=list(edges.values()), sites=sites)
