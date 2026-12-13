import { describe, expect, it } from "vitest";
import type { Datacenter, DcEdge, DcGroup, DcNode } from "../types/api";
import {
  NODE_H,
  absolute,
  edgeLabel,
  edgeStatus,
  edgeVlans,
  filterDatacenter,
  layoutDatacenter,
  linksOf,
  spreadEnds,
  vlanText,
} from "./datacenter";

const node = (id: string, layer: DcNode["layer"], over: Partial<DcNode> = {}): DcNode => ({
  id,
  layer,
  kind: "device",
  label: id,
  group: null,
  device_id: null,
  compute_host_id: null,
  management_ip: null,
  vendor: null,
  model: null,
  device_type: null,
  status: "ok",
  lines: [],
  x: null,
  y: null,
  ...over,
});
const group = (id: string, layer: DcGroup["layer"], over: Partial<DcGroup> = {}): DcGroup => ({
  id,
  layer,
  label: id,
  kind: "cluster",
  detail: null,
  status: "ok",
  x: null,
  y: null,
  ...over,
});
const edge = (source: string, target: string, kind: DcEdge["kind"], ports: [string, string][], status: "ok" | "down" | "one-end" = "ok"): DcEdge => ({
  id: `${kind}:${source}|${target}`,
  source,
  target,
  kind,
  links: ports.map(([a, b]) => ({ source_port: a, target_port: b, detail: null, status })),
});

const dc: Datacenter = {
  nodes: [
    node("leaf", "network"),
    node("spine", "network"),
    node("fw", "network", { kind: "external" }),
    node("h1", "compute", { kind: "host", group: "c1" }),
    node("h2", "compute", { kind: "host", group: "c1" }),
    node("mds", "san", { group: "f1" }),
    node("array", "storage"),
  ],
  groups: [group("c1", "compute"), group("f1", "san", { kind: "fabric" }), group("empty", "compute")],
  edges: [
    edge("leaf", "spine", "ethernet", [["Eth1/49", "Eth1/1"], ["Eth1/50", "Eth1/2"]]),
    edge("fw", "spine", "ethernet", [["port1", "Eth1/48"]], "one-end"),
    edge("h1", "leaf", "ethernet", [["ens1f0", "Eth1/5"]]),
    edge("h1", "mds", "fc", [["fc0", "fc1/3"]], "down"),
    edge("c1", "array", "storage", [["nfs_ds01", "svm:vol"]]),
  ],
  sites: [],
  counts: {},
};

describe("data center layout", () => {
  it("draws the bands top to bottom: network, compute, SAN, storage", () => {
    const l = layoutDatacenter(dc);
    expect(l.lanes.map((x) => x.layer)).toEqual(["network", "compute", "san", "storage"]);
    const y = (id: string) => absolute(l, dc.nodes.find((n) => n.id === id)!).y;
    expect(y("spine")).toBeLessThan(y("h1"));
    expect(y("h1")).toBeLessThan(y("mds"));
    expect(y("mds")).toBeLessThan(y("array"));
  });

  it("puts members inside their group and leaves empty groups out", () => {
    const l = layoutDatacenter(dc);
    const box = l.groups.c1;
    expect(box.w).toBeGreaterThan(0);
    expect(l.nodes.h1.x).toBeGreaterThanOrEqual(0);
    expect(l.nodes.h2.y + NODE_H).toBeLessThanOrEqual(box.h);
    expect(l.groups.empty).toBeUndefined();
  });

  it("puts the busiest network devices first and unmanaged neighbours last", () => {
    const l = layoutDatacenter(dc);
    // The unmanaged firewall gets a row of its own, under the switches.
    expect(l.nodes.fw.y).toBeGreaterThan(l.nodes.spine.y);
    expect(l.nodes.fw.y).toBeGreaterThan(l.nodes.leaf.y);
    const busy = { ...dc, edges: [...dc.edges, edge("spine", "x", "ethernet", [["a", "b"]])] };
    const b = layoutDatacenter(busy);
    expect(b.nodes.spine.x).toBeLessThan(b.nodes.leaf.x);
  });

  it("keeps saved positions unless asked to lay out again", () => {
    const saved = {
      ...dc,
      nodes: dc.nodes.map((n) => (n.id === "leaf" ? { ...n, x: 5, y: 7 } : n)),
      groups: dc.groups.map((g) => (g.id === "c1" ? { ...g, x: 100, y: 200 } : g)),
    };
    expect(layoutDatacenter(saved).nodes.leaf).toEqual({ x: 5, y: 7 });
    expect(layoutDatacenter(saved).groups.c1).toMatchObject({ x: 100, y: 200 });
    expect(layoutDatacenter(saved, true).nodes.leaf).not.toEqual({ x: 5, y: 7 });
  });
});

describe("data center links", () => {
  it("labels and states", () => {
    expect(edgeLabel(dc.edges[2])).toBe("ens1f0 ↔ Eth1/5");
    expect(edgeLabel(dc.edges[0])).toBe("2 links");
    expect(edgeStatus(dc.edges[0])).toBe("ok");
    expect(edgeStatus(dc.edges[1])).toBe("one-end");
    expect(edgeStatus(dc.edges[3])).toBe("down");
  });

  it("lists a node's links from its side", () => {
    const rows = linksOf(dc, "leaf");
    expect(rows).toContainEqual(expect.objectContaining({ other: "spine", mine: "Eth1/49", theirs: "Eth1/1" }));
    expect(rows).toContainEqual(expect.objectContaining({ other: "h1", mine: "Eth1/5", theirs: "ens1f0" }));
    expect(linksOf(dc, "c1")).toEqual([expect.objectContaining({ other: "array", kind: "storage" })]);
  });

  it("filters layers and unmanaged neighbours, with their links", () => {
    const f = filterDatacenter(dc, new Set(["network", "compute"]), false);
    expect(f.nodes.map((n) => n.id).sort()).toEqual(["h1", "h2", "leaf", "spine"]);
    expect(f.groups.map((g) => g.id)).toEqual(["c1", "empty"]);
    expect(f.edges.map((e) => e.kind)).toEqual(["ethernet", "ethernet"]);
  });
});

describe("iSCSI and VLANs", () => {
  const iscsi: DcEdge = {
    id: "iscsi:h2|leaf",
    source: "h2",
    target: "leaf",
    kind: "iscsi",
    links: [
      { source_port: "vmnic4", target_port: "Eth1/7", detail: null, status: "ok", vlans: ["30"], roles: ["iscsi"] },
      { source_port: "vmnic5", target_port: "Eth1/8", detail: null, status: "ok", vlans: ["31", "30"], roles: ["iscsi"] },
    ],
  };
  const withIscsi: Datacenter = { ...dc, edges: [...dc.edges, iscsi] };

  it("names the VLANs", () => {
    expect(vlanText([])).toBe("");
    expect(vlanText(["30"])).toBe("VLAN 30");
    expect(vlanText(["trunk"])).toBe("VLANs trunk");
    expect(vlanText(["10", "20", "30", "40", "50", "60"])).toBe("VLANs 10, 20, 30, 40 +2");
    expect(edgeVlans(iscsi)).toEqual(["30", "31"]);
    expect(edgeLabel({ ...iscsi, links: [iscsi.links[0]] })).toBe("vmnic4 ↔ Eth1/7 · VLAN 30");
  });

  it("filters by kind of link", () => {
    const all = new Set(["network", "compute", "san", "storage"] as const);
    const only = filterDatacenter(withIscsi, new Set(all), true, new Set(["iscsi"]));
    expect(only.edges.map((e) => e.id)).toEqual(["iscsi:h2|leaf"]);
    expect(only.nodes.length).toBe(withIscsi.nodes.length); // the boxes stay
    expect(filterDatacenter(withIscsi, new Set(all), true).edges.length).toBe(withIscsi.edges.length);
  });

  it("gives each link its VLANs and roles", () => {
    const rows = linksOf(withIscsi, "h2");
    expect(rows[0]).toMatchObject({ kind: "iscsi", mine: "vmnic4", theirs: "Eth1/7", vlans: ["30"], roles: ["iscsi"] });
    expect(linksOf(withIscsi, "h1").every((r) => Array.isArray(r.vlans))).toBe(true);
  });
});

describe("spreadEnds", () => {
  it("spreads the cables of one side of a box, ordered by their other end", () => {
    const pos = new Map([
      ["leaf", { x: 500, y: 0 }],
      ["h1", { x: 100, y: 300 }],
      ["h2", { x: 900, y: 300 }],
    ]);
    const edges = [
      { id: "e2", source: "leaf", target: "h2" },
      { id: "e1", source: "h1", target: "leaf" }, // drawn downwards from the leaf
      { id: "e3", source: "leaf", target: "h1" },
    ];
    const s = new Map([...spreadEnds(edges, pos)].map(([k, v]) => [k, v.shift]));
    // three cables under the leaf: the two to h1 on the left, the one to h2 on the right
    expect([s.get("e1|leaf"), s.get("e3|leaf"), s.get("e2|leaf")]).toEqual([-26, 0, 26]);
    expect(s.get("e2|h2")).toBe(0); // alone on top of h2
    expect([s.get("e1|h1"), s.get("e3|h1")]).toEqual([-13, 13]);
    expect(spreadEnds(edges, pos).get("e2|leaf")?.rank).toBe(2);
  });
});
