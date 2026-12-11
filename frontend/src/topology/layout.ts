import dagre from "@dagrejs/dagre";
import type { TopologyEdge, TopologyLink, TopologyNode } from "../types/api";

export const NODE_WIDTH = 210;
export const NODE_HEIGHT = 72;

export interface Point {
  x: number;
  y: number;
}

/**
 * Positions for every node. Saved positions win (unless `ignoreSaved`); the others come
 * from a top-down dagre layout in which each edge points from the better-connected node
 * to the less-connected one, so core switches end up at the top and leaves below.
 */
export function layoutGraph(
  nodes: TopologyNode[],
  edges: TopologyEdge[],
  ignoreSaved = false,
): Record<string, Point> {
  const degree = new Map<string, number>();
  for (const e of edges) {
    degree.set(e.source, (degree.get(e.source) ?? 0) + e.links.length);
    degree.set(e.target, (degree.get(e.target) ?? 0) + e.links.length);
  }

  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "TB", nodesep: 40, ranksep: 90, marginx: 20, marginy: 20 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of nodes) g.setNode(n.id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  for (const e of edges) {
    const ds = degree.get(e.source) ?? 0;
    const dt = degree.get(e.target) ?? 0;
    // Ties: managed devices above external neighbours, then by id for stability.
    const sourceFirst =
      ds !== dt ? ds > dt : e.source.startsWith("device:") || (!e.target.startsWith("device:") && e.source < e.target);
    if (sourceFirst) g.setEdge(e.source, e.target);
    else g.setEdge(e.target, e.source);
  }
  dagre.layout(g);

  const out: Record<string, Point> = {};
  for (const n of nodes) {
    if (!ignoreSaved && n.x != null && n.y != null) {
      out[n.id] = { x: n.x, y: n.y };
    } else {
      const p = g.node(n.id);
      // dagre gives centres; React Flow wants the top-left corner.
      out[n.id] = { x: Math.round(p.x - NODE_WIDTH / 2), y: Math.round(p.y - NODE_HEIGHT / 2) };
    }
  }
  return out;
}

/** Abbreviate long interface names for labels: TenGigabitEthernet1/1/1 -> Te1/1/1. */
export function shortPort(port: string | null): string {
  if (!port) return "?";
  const prefixes: [RegExp, string][] = [
    [/^HundredGig(abit)?E(thernet)?/i, "Hu"],
    [/^FortyGig(abit)?E(thernet)?/i, "Fo"],
    [/^TwentyFiveGig(abit)?E(thernet)?/i, "Twe"],
    [/^TenGig(abit)?E(thernet)?/i, "Te"],
    [/^GigabitEthernet/i, "Gi"],
    [/^FastEthernet/i, "Fa"],
    [/^Ethernet/i, "Eth"],
  ];
  for (const [re, short] of prefixes) if (re.test(port)) return port.replace(re, short);
  return port;
}

export function linkLabel(link: TopologyLink): string {
  return `${shortPort(link.source_port)} ↔ ${shortPort(link.target_port)}`;
}

export function edgeLabel(edge: TopologyEdge): string {
  return edge.links.length === 1 ? linkLabel(edge.links[0]) : `${edge.links.length} links`;
}

/** An edge is "confirmed" when every one of its links was reported by both ends. */
export function edgeConfirmed(edge: TopologyEdge): boolean {
  return edge.links.every((l) => l.confirmed);
}
