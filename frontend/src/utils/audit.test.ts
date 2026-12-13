import { describe, expect, it } from "vitest";
import { actionLabel, detailSummary, localToIso, targetLabel } from "./audit";

describe("audit helpers", () => {
  it("labels actions", () => {
    expect(actionLabel("create_device")).toBe("Create device");
    expect(actionLabel("login")).toBe("Login");
    expect(actionLabel("")).toBe("");
  });

  it("labels targets", () => {
    expect(targetLabel({ target_type: "devices", target_id: "4", target_name: "sw1" })).toBe("sw1");
    expect(targetLabel({ target_type: "devices", target_id: "4", target_name: null })).toBe("devices #4");
    expect(targetLabel({ target_type: "auth", target_id: null, target_name: null })).toBe("auth");
    expect(targetLabel({ target_type: null, target_id: null, target_name: null })).toBe("");
  });

  it("summarises the detail", () => {
    expect(detailSummary(null)).toBe("");
    expect(detailSummary({ error: "Device not found" })).toBe("Device not found");
    expect(detailSummary({ request: { hostname: "sw1", password: "***", tags: ["a"] } })).toBe(
      'hostname=sw1, password=***, tags=["a"]',
    );
    expect(detailSummary({ request: { name: "x".repeat(200) } }, 20)).toHaveLength(20);
  });

  it("converts local times", () => {
    expect(localToIso("")).toBeUndefined();
    expect(localToIso("nonsense")).toBeUndefined();
    expect(localToIso("2026-12-13T10:00")).toMatch(/^2026-12-13T\d\d:00:00\.000Z$/);
  });
});
