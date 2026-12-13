import { describe, expect, it } from "vitest";
import type { ComputeConnection, HciDisk, HciFinding, HostNic } from "../types/api";
import {
  DEFAULT_API_PORT,
  PLATFORM_LABEL,
  areaStatus,
  badDisks,
  confirmed,
  connectionMatches,
  countConnections,
  featureLevel,
  formatMhz,
  formatSpeed,
  isComputePlatform,
  location,
  ovcHealthy,
  peerLabel,
  viaLabel,
} from "./compute";

const conn = (over: Partial<ComputeConnection> = {}): ComputeConnection => ({
  kind: "network",
  manager_id: 1,
  source: "esx01.lab.local",
  source_port: "vmnic0",
  source_detail: "f4:03:43:aa:bb:00",
  target_device_id: 2,
  target_name: "leaf-01",
  target_port: "Eth1/5",
  target_detail: null,
  via: ["hypervisor-cdp"],
  status: "matched",
  ...over,
});

describe("compute helpers", () => {
  it("knows the virtualisation platforms", () => {
    expect(isComputePlatform("vmware_vcenter")).toBe(true);
    expect(isComputePlatform("microsoft_hyperv")).toBe(true);
    expect(isComputePlatform("hpe_morpheus")).toBe(true);
    expect(isComputePlatform("hpe_simplivity")).toBe(true);
    expect(PLATFORM_LABEL.hpe_simplivity).toBe("HPE SimpliVity (OVC)");
    expect(DEFAULT_API_PORT.hpe_simplivity).toBe(443);
    expect(isComputePlatform("netapp_ontap")).toBe(false);
    expect(isComputePlatform(null)).toBe(false);
  });

  it("formats speeds and frequencies", () => {
    expect(formatSpeed(25000)).toBe("25G");
    expect(formatSpeed(2500)).toBe("2.5G");
    expect(formatSpeed(100)).toBe("100M");
    expect(formatSpeed(null)).toBe("—");
    expect(formatMhz(2294)).toBe("2.29 GHz");
    expect(formatMhz(96000)).toBe("96.0 GHz");
    expect(formatMhz(800)).toBe("800 MHz");
  });

  it("describes how a connection was found", () => {
    expect(viaLabel(["hypervisor-cdp", "switch-lldp"])).toBe("CDP (host) + LLDP (switch)");
    expect(viaLabel(["fc-login"])).toBe("FC login");
    expect(confirmed(conn({ via: ["hypervisor-cdp", "switch-lldp"] }))).toBe(true);
    expect(confirmed(conn())).toBe(false);
  });

  it("counts and filters connections", () => {
    const rows = [conn(), conn({ status: "down" }), conn({ status: "unmatched" }), conn({ status: "ambiguous" })];
    expect(countConnections(rows)).toEqual({ total: 4, matched: 1, problems: 2, vlanIssues: 0 });
    expect(connectionMatches(conn(), "LEAF-01")).toBe(true);
    expect(connectionMatches(conn(), "aa:bb:00")).toBe(true);
    expect(connectionMatches(conn(), "spine")).toBe(false);
    expect(connectionMatches(conn(), " ")).toBe(true);
  });

  it("labels a NIC's peer", () => {
    const nic: HostNic = { name: "vmnic1", mac: null, speed_mbps: 25000, link_up: true, switch: null, peer: null };
    expect(peerLabel(nic)).toBe("");
    expect(
      peerLabel({
        ...nic,
        peer: { protocol: "lldp", system: null, port: "Ethernet1/5", address: "10.0.0.12", chassis_id: null, platform: null, vlan: null },
      }),
    ).toBe("10.0.0.12 Ethernet1/5");
    expect(location(["DC0", null, "Prod/SQL"])).toBe("DC0 / Prod/SQL");
    expect(location([])).toBe("—");
  });
});

describe("SimpliVity checks", () => {
  const f = (severity: HciFinding["severity"], area: HciFinding["area"]): HciFinding => ({
    severity,
    area,
    target: "cluster C1",
    message: "",
    check: area,
  });

  it("keeps the worst result of each area", () => {
    const s = areaStatus([f("ok", "arbiter"), f("error", "arbiter"), f("warning", "version"), f("ok", "version")]);
    expect(s.arbiter).toBe("error");
    expect(s.version).toBe("warning");
    expect(s.storage).toBeNull();
  });

  it("knows a healthy virtual controller", () => {
    expect(ovcHealthy({ state: "ALIVE" })).toBe(true);
    expect(ovcHealthy({ state: "alive" })).toBe(true);
    expect(ovcHealthy({ state: "FAULTY" })).toBe(false);
    expect(ovcHealthy({ state: null })).toBe(false);
  });

  it("lists the disks that need attention", () => {
    const disk = (over: Partial<HciDisk>): HciDisk => ({
      slot: 1,
      serial_number: "S1",
      model: null,
      firmware: null,
      status: "Healthy",
      health: "HEALTHY",
      capacity_bytes: null,
      life_remaining: 90,
      media_type: "SSD",
      ...over,
    });
    const failed = disk({ slot: 3, status: "Failed", health: "FAILED" });
    const worn = disk({ slot: 2, life_remaining: 8 });
    expect(badDisks([disk({}), failed, worn, disk({ life_remaining: null })])).toEqual([failed, worn]);
  });

  it("shows an uncommitted feature level", () => {
    expect(featureLevel({ current_feature_level: 4, potential_feature_level: 5 })).toBe("4 of 5");
    expect(featureLevel({ current_feature_level: 5, potential_feature_level: 5 })).toBeNull();
    expect(featureLevel({ current_feature_level: null, potential_feature_level: 5 })).toBeNull();
  });
});
