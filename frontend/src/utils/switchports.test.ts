import { describe, expect, it } from "vitest";
import type { SwitchPortRow } from "../types/api";
import { filterPorts, modeSummary, portVlans } from "./switchports";

function port(extra: Partial<SwitchPortRow> = {}): SwitchPortRow {
  return {
    name: "Ethernet1/11",
    mode: "trunk",
    access_vlan: null,
    native_vlan: 10,
    allowed_vlans: "10,20,100",
    voice_vlan: null,
    mac_count: 1,
    neighbor: null,
    hosts: [],
    host_vlans: [],
    issues: [],
    ...extra,
  };
}

describe("switch ports", () => {
  it("describes a port's VLANs", () => {
    expect(portVlans(port())).toBe("trunk 10,20,100 (native 10)");
    expect(portVlans(port({ allowed_vlans: "1-4094", native_vlan: null }))).toBe("trunk all");
    expect(portVlans(port({ allowed_vlans: "", native_vlan: null }))).toBe("trunk none");
    expect(portVlans(port({ mode: "access", access_vlan: 30 }))).toBe("access 30");
    expect(portVlans(port({ mode: "routed" }))).toBe("routed");
    expect(portVlans(null)).toBe("");
  });

  it("filters and counts ports", () => {
    const rows = [
      port(),
      port({ name: "Ethernet1/12", hosts: ["esx01 vmnic1"], issues: ["VLAN 110 not allowed"] }),
      port({ name: "Ethernet1/32", mode: "access", access_vlan: 30 }),
    ];
    expect(filterPorts(rows, "", true).map((p) => p.name)).toEqual(["Ethernet1/12"]);
    expect(filterPorts(rows, "esx01", false).map((p) => p.name)).toEqual(["Ethernet1/12"]);
    expect(filterPorts(rows, "access 30", false).map((p) => p.name)).toEqual(["Ethernet1/32"]);
    expect(modeSummary(rows)).toBe("3 ports · 1 access · 2 trunk");
  });
});
