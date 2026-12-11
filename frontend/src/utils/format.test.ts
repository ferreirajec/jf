import { describe, expect, it } from "vitest";
import { credentialSummary, formatUptime } from "./format";

describe("formatUptime", () => {
  it("formats days, hours and minutes", () => {
    expect(formatUptime(1234567)).toBe("14d 6h");
    expect(formatUptime(3700)).toBe("1h 1m");
    expect(formatUptime(120)).toBe("2m");
    expect(formatUptime(null)).toBe("—");
  });
});

describe("credentialSummary", () => {
  it("describes v2c and the v3 security level", () => {
    const base = { snmp_username: null, auth_protocol: null, priv_protocol: null };
    expect(credentialSummary({ ...base, kind: "snmp-v2c" })).toBe("SNMP v2c");
    expect(
      credentialSummary({ kind: "snmp-v3", snmp_username: "u", auth_protocol: "SHA", priv_protocol: "AES" }),
    ).toBe("SNMP v3 u · authPriv (SHA/AES)");
    expect(credentialSummary({ ...base, kind: "snmp-v3", snmp_username: "u" })).toBe("SNMP v3 u · noAuthNoPriv");
  });
});
