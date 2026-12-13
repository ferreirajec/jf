import type { Datacenter, DcEdge, DcEdgeKind, DcGroup, DcLayer, DcLink, DcNode, DcStatus } from "../types/api";

/** Top to bottom: what the diagram draws in each band. */
export const LAYERS: [DcLayer, string][] = [
  ["network", "Network"],
  ["compute", "Compute"],
  ["san", "SAN"],
  ["storage", "Storage"],
];

export const STATUS_COLOR: Record<DcStatus, string> = {
  ok: "#059669",
  warning: "#d97706",
  error: "#dc2626",
  down: "#dc2626",
  unknown: "#94a3b8",
};

export const EDGE_COLOR: Record<DcEdge["kind"], string> = {
  ethernet: "#64748b",
  iscsi: "#0284c7",
  fc: "#7c3aed",
  storage: "#0d9488",
};

export const EDGE_LABEL: Record<DcEdge["kind"], string> = {
  ethernet: "Ethernet",
  iscsi: "iSCSI (host NIC → switch)",
  fc: "Fibre Channel",
  storage: "Datastore / iSCSI target → array",
};

/** The kinds of link, as the filter offers them. */
export const EDGE_KINDS: [DcEdgeKind, string][] = [
  ["ethernet", "Ethernet"],
  ["iscsi", "iSCSI"],
  ["fc", "FC"],
  ["storage", "Storage"],
];

/** "VLAN 30", "VLANs 10, 20, 120", "VLANs 10, 20, 30, 40 +2". */
export function vlanText(vlans: string[] | undefined, max = 4): string {
  if (!vlans || vlans.length === 0) return "";
  const shown = vlans.slice(0, max).join(", ");
  const more = vlans.length > max ? ` +${vlans.length - max}` : "";
  return `${vlans.length === 1 && !vlans[0].includes("-") && vlans[0] !== "trunk" ? "VLAN" : "VLANs"} ${shown}${more}`;
}

export const NODE_W = 210;
export const NODE_H = 96;
const GAP = 28;
const PAD = 16;
const HEAD = 46; // group title and detail
const LANE_GAP = 70;
const LANE_LABEL = 130; // room on the left for the band's name
const MAX_ROW = 1900;
const GROUP_COLUMNS = 3;

export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface Layout {
  groups: Record<string, Box>; // absolute
  nodes: Record<string, { x: number; y: number }>; // relative to the group when in one
  lanes: { layer: DcLayer; label: string; box: Box }[];
}

/** Links per node, to put the busiest network devices (spines, cores) first. */
function degree(edges: DcEdge[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const e of edges) {
    for (const id of [e.source, e.target]) out.set(id, (out.get(id) ?? 0) + e.links.length);
  }
  return out;
}

/**
 * Bands from top to bottom (network, compute, SAN, storage); in each band the groups
 * (clusters, fabrics) as boxes with their members in a grid, and the loose nodes, left to
 * right, wrapping into more rows when a band gets too wide. Saved positions win unless
 * ignoreSaved.
 */
export function layoutDatacenter(dc: Datacenter, ignoreSaved = false): Layout {
  const deg = degree(dc.edges);
  const members = new Map<string, DcNode[]>();
  for (const n of dc.nodes) if (n.group) members.set(n.group, [...(members.get(n.group) ?? []), n]);

  // breakBefore: start a new row (unmanaged neighbours go under the inventory's devices).
  type Item = {
    w: number;
    h: number;
    place: (x: number, y: number) => void;
    breakBefore?: boolean;
  };
  const layout: Layout = { groups: {}, nodes: {}, lanes: [] };
  const rowsByLayer: { layer: DcLayer; label: string; rows: Item[][] }[] = [];

  for (const [layer, label] of LAYERS) {
    const items: Item[] = [];
    for (const g of dc.groups.filter((x) => x.layer === layer)) {
      const kids = members.get(g.id) ?? [];
      if (kids.length === 0) continue;
      const cols = Math.min(GROUP_COLUMNS, kids.length);
      const w = cols * NODE_W + (cols - 1) * GAP + 2 * PAD;
      const h = HEAD + Math.ceil(kids.length / cols) * (NODE_H + GAP) - GAP + PAD;
      items.push({
        w,
        h,
        place: (x, y) => {
          layout.groups[g.id] = { x, y, w, h };
          kids.forEach((n, i) => {
            layout.nodes[n.id] = {
              x: PAD + (i % cols) * (NODE_W + GAP),
              y: HEAD + Math.floor(i / cols) * (NODE_H + GAP),
            };
          });
        },
      });
    }
    const loose = dc.nodes
      .filter((n) => n.layer === layer && !n.group)
      .sort(
        (a, b) =>
          (a.kind === "external" ? 1 : 0) - (b.kind === "external" ? 1 : 0) ||
          (deg.get(b.id) ?? 0) - (deg.get(a.id) ?? 0),
      );
    loose.forEach((n, i) => {
      items.push({
        w: NODE_W,
        h: NODE_H,
        place: (x, y) => (layout.nodes[n.id] = { x, y }),
        breakBefore: n.kind === "external" && i > 0 && loose[i - 1].kind !== "external",
      });
    });
    if (items.length === 0) continue;
    const rows: Item[][] = [[]];
    let width = 0;
    for (const item of items) {
      if (width > 0 && (item.breakBefore || width + item.w > MAX_ROW)) {
        rows.push([]);
        width = 0;
      }
      rows[rows.length - 1].push(item);
      width += item.w + GAP * 2;
    }
    rowsByLayer.push({ layer, label, rows });
  }

  const rowWidth = (row: Item[]) => row.reduce((s, i) => s + i.w, 0) + (row.length - 1) * GAP * 2;
  const widest = Math.max(0, ...rowsByLayer.flatMap((l) => l.rows.map(rowWidth)));
  let y = 0;
  for (const { layer, label, rows } of rowsByLayer) {
    const top = y;
    for (const row of rows) {
      let x = LANE_LABEL + (widest - rowWidth(row)) / 2;
      const h = Math.max(...row.map((i) => i.h));
      for (const item of row) {
        item.place(x, y + (h - item.h) / 2);
        x += item.w + GAP * 2;
      }
      y += h + GAP * 2;
    }
    const height = y - top - GAP * 2;
    layout.lanes.push({
      layer,
      label,
      box: {
        x: 0,
        y: top - GAP,
        w: LANE_LABEL + widest + GAP,
        h: height + GAP * 2,
      },
    });
    y += LANE_GAP;
  }

  if (!ignoreSaved) {
    for (const g of dc.groups) {
      const box = layout.groups[g.id];
      if (box && g.x != null && g.y != null) layout.groups[g.id] = { ...box, x: g.x, y: g.y };
    }
    for (const n of dc.nodes) {
      if (n.x != null && n.y != null && layout.nodes[n.id]) layout.nodes[n.id] = { x: n.x, y: n.y };
    }
  }
  return layout;
}

/** Where a node is on the canvas: its position plus its group's. */
export function absolute(layout: Layout, node: Pick<DcNode, "id" | "group">): { x: number; y: number } {
  const p = layout.nodes[node.id] ?? { x: 0, y: 0 };
  const g = node.group ? layout.groups[node.group] : undefined;
  return g ? { x: g.x + p.x, y: g.y + p.y } : p;
}

/** "Eth1/5 ↔ ens1f0", or "3 links". */
export function edgeLabel(e: DcEdge): string {
  if (e.links.length === 1) return linkLabel(e.links[0], true);
  return `${e.links.length} links`;
}

export function linkLabel(l: DcLink, withVlans = false): string {
  const ports = `${l.source_port ?? "?"} ↔ ${l.target_port ?? "?"}`;
  const vlans = withVlans ? vlanText(l.vlans, 3) : "";
  return vlans ? `${ports} · ${vlans}` : ports;
}

/** What disagrees between the hosts' VLANs and the switch ports, across an edge's links. */
export function edgeIssues(e: DcEdge): string[] {
  return e.links.flatMap((l) => l.issues ?? []);
}

/** The worst state of an edge's links decides how it is drawn. */
export function edgeStatus(e: DcEdge): DcLink["status"] {
  if (e.links.some((l) => l.status === "down")) return "down";
  if (e.links.length > 0 && e.links.every((l) => l.status === "one-end")) return "one-end";
  return "ok";
}

/** Only the layers and kinds of link asked for, without the unmanaged neighbours if so wished. */
export function filterDatacenter(
  dc: Datacenter,
  layers: Set<DcLayer>,
  external: boolean,
  kinds?: Set<DcEdgeKind>,
): Datacenter {
  const nodes = dc.nodes.filter((n) => layers.has(n.layer) && (external || n.kind !== "external"));
  const groups = dc.groups.filter((g) => layers.has(g.layer));
  const ids = new Set([...nodes.map((n) => n.id), ...groups.map((g) => g.id)]);
  return {
    ...dc,
    nodes,
    groups,
    edges: dc.edges.filter((e) => ids.has(e.source) && ids.has(e.target) && (!kinds || kinds.has(e.kind))),
  };
}

/** The links of a node or group, each seen from its side: [my port, other end, its port]. */
export interface LinkRow {
  other: string;
  kind: DcEdge["kind"];
  mine: string | null;
  theirs: string | null;
  detail: string | null;
  status: DcLink["status"];
  vlans: string[];
  roles: string[];
  issues: string[];
}

export function linksOf(dc: Datacenter, id: string): LinkRow[] {
  const label = new Map<string, string>([
    ...dc.nodes.map((n) => [n.id, n.label] as [string, string]),
    ...dc.groups.map((g) => [g.id, g.label] as [string, string]),
  ]);
  return dc.edges
    .filter((e) => e.source === id || e.target === id)
    .flatMap((e) =>
      e.links.map((l) => {
        const mine = e.source === id;
        return {
          other: label.get(mine ? e.target : e.source) ?? "?",
          kind: e.kind,
          mine: mine ? l.source_port : l.target_port,
          theirs: mine ? l.target_port : l.source_port,
          detail: l.detail,
          status: l.status,
          vlans: l.vlans ?? [],
          roles: l.roles ?? [],
          issues: l.issues ?? [],
        };
      }),
    );
}

export function groupOf(dc: Datacenter, id: string | null): DcGroup | undefined {
  return id ? dc.groups.find((g) => g.id === id) : undefined;
}

/** The VLANs an edge carries, across its links, in order. */
export function edgeVlans(e: DcEdge): string[] {
  const out: string[] = [];
  for (const l of e.links) for (const v of l.vlans ?? []) if (!out.includes(v)) out.push(v);
  return out;
}

/**
 * Where each cable meets its box: the cables leaving one side of a box (top or bottom) are
 * spread along it, ordered by where their other end is, so they leave side by side like
 * ports and do not cross right at the box. Returns `${edgeId}|${nodeId}` -> sideways shift,
 * and the cable's place on that side (to stagger the port names).
 */
export function spreadEnds(
  edges: Pick<DcEdge, "id" | "source" | "target">[],
  pos: Map<string, { x: number; y: number }>,
  width = NODE_W - 40,
  gap = 26,
): Map<string, { shift: number; rank: number }> {
  const sides = new Map<string, { edge: string; other: number }[]>();
  for (const e of edges) {
    const flip = (pos.get(e.source)?.y ?? 0) > (pos.get(e.target)?.y ?? 0);
    const [upper, lower] = flip ? [e.target, e.source] : [e.source, e.target];
    for (const [node, side, other] of [
      [upper, "bottom", lower],
      [lower, "top", upper],
    ] as const) {
      const key = `${node}|${side}`;
      const list = sides.get(key) ?? [];
      list.push({ edge: e.id, other: pos.get(other)?.x ?? 0 });
      sides.set(key, list);
    }
  }
  const out = new Map<string, { shift: number; rank: number }>();
  for (const [key, list] of sides) {
    const node = key.slice(0, key.lastIndexOf("|"));
    list.sort((a, b) => a.other - b.other || a.edge.localeCompare(b.edge));
    const step = list.length > 1 ? Math.min(gap, width / (list.length - 1)) : 0;
    list.forEach((item, i) =>
      out.set(`${item.edge}|${node}`, {
        shift: (i - (list.length - 1) / 2) * step,
        rank: i,
      }),
    );
  }
  return out;
}
