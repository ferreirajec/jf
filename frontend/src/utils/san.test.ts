import { describe, expect, it } from "vitest";
import type { SanPort } from "../types/api";
import { formatCount, portErrors, portRole, wwnMatches } from "./san";

const port = (extra: Partial<SanPort>): SanPort => ({
  name: "0",
  index: 0,
  state: "Online",
  online: true,
  port_type: "F",
  speed: "16G",
  wwpn: null,
  vsan: null,
  neighbor: null,
  port_channel: null,
  detail: null,
  crc_errors: 0,
  link_failures: 0,
  sync_losses: 0,
  signal_losses: 0,
  ...extra,
});

describe("san helpers", () => {
  it("adds up the error counters", () => {
    expect(portErrors(port({}))).toBe(0);
    expect(portErrors(port({ crc_errors: 1200, link_failures: 2, signal_losses: 9 }))).toBe(1202);
    expect(portErrors(port({ crc_errors: null, link_failures: null, sync_losses: null }))).toBe(0);
  });

  it("formats counters like the switches", () => {
    expect(formatCount(null)).toBe("—");
    expect(formatCount(42)).toBe("42");
    expect(formatCount(665_000)).toBe("665k");
    expect(formatCount(7_000_000)).toBe("7.0m");
    expect(formatCount(1_200_000_000)).toBe("1.2g");
  });

  it("names port roles", () => {
    expect(portRole("F")).toBe("device");
    expect(portRole("TE")).toBe("ISL");
    expect(portRole(null)).toBe("");
  });

  it("matches WWPNs with or without colons", () => {
    expect(wwnMatches("10:00:00:10:9b:11:22:01", "9B1122")).toBe(true);
    expect(wwnMatches("10:00:00:10:9b:11:22:01", "9b:11:22:01")).toBe(true);
    expect(wwnMatches("10:00:00:10:9b:11:22:01", "ff")).toBe(false);
    expect(wwnMatches("10:00:00:10:9b:11:22:01", "")).toBe(false);
  });
});
