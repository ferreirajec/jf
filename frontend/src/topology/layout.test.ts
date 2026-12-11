import { describe, expect, it } from "vitest";
import type { TopologyEdge, TopologyNode } from "../types/api";
import { edgeConfirmed, edgeLabel, layoutGraph, shortPort } from "./layout";

function node(id: string, extra: Partial<TopologyNode> = {}): TopologyNode {
  return {
    id,
    kind: id.startsWith("device:") ? "device" : "external",
    label: id,
    device_id: null,
    management_ip: null,
    vendor: null,
    model: null,
    device_type: null,
    status: null,
    health_status: null,
    site: null,
    platform: null,
    description: null,
    x: null,
    y: null,
    ...extra,
  };
}

const link = (a: string, b: string, confirmed = true) => ({
  source_port: a,
  target_port: b,
  protocols: ["lldp"],
  confirmed,
});

describe("layoutGraph", () => {
  const nodes = [node("device:1"), node("device:2"), node("device:3"), node("external:x")];
  const edges: TopologyEdge[] = [
    { id: "a", source: "device:2", target: "device:1", links: [link("Eth1", "Gi1")] },
    { id: "b", source: "device:1", target: "device:3", links: [link("Eth2", "Gi1")] },
    { id: "c", source: "device:1", target: "external:x", links: [link("Eth3", "eth0")] },
  ];

  it("puts the best-connected node on top", () => {
    const pos = layoutGraph(nodes, edges);
    expect(pos["device:1"].y).toBeLessThan(pos["device:2"].y);
    expect(pos["device:1"].y).toBeLessThan(pos["external:x"].y);
    expect(pos["device:2"].y).toBe(pos["device:3"].y);
  });

  it("keeps saved positions unless asked to ignore them", () => {
    const saved = nodes.map((n) => (n.id === "device:3" ? { ...n, x: 999, y: 555 } : n));
    expect(layoutGraph(saved, edges)["device:3"]).toEqual({ x: 999, y: 555 });
    expect(layoutGraph(saved, edges, true)["device:3"]).not.toEqual({ x: 999, y: 555 });
  });
});

describe("labels", () => {
  it("abbreviates interface names", () => {
    expect(shortPort("TenGigabitEthernet1/1/1")).toBe("Te1/1/1");
    expect(shortPort("GigabitEthernet1/0/2")).toBe("Gi1/0/2");
    expect(shortPort("Ethernet49/1")).toBe("Eth49/1");
    expect(shortPort("00:1c:73:00:bb:31")).toBe("00:1c:73:00:bb:31");
    expect(shortPort(null)).toBe("?");
  });

  it("labels single and parallel links", () => {
    const one: TopologyEdge = { id: "e", source: "a", target: "b", links: [link("TenGigabitEthernet1/1/1", "Ethernet3/1")] };
    expect(edgeLabel(one)).toBe("Te1/1/1 ↔ Eth3/1");
    const two = { ...one, links: [...one.links, link("Te1/1/2", "Ethernet4/1", false)] };
    expect(edgeLabel(two)).toBe("2 links");
    expect(edgeConfirmed(one)).toBe(true);
    expect(edgeConfirmed(two)).toBe(false);
  });
});
