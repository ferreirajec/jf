import { describe, expect, it } from "vitest";
import { canEditDevices, canReadAudit, canRequestJobs, passwordHint, ROLES } from "./roles";

describe("roles", () => {
  it("lists every role once", () => {
    expect(new Set(ROLES.map((r) => r.value)).size).toBe(7);
  });

  it("hides what a role cannot do", () => {
    expect(canRequestJobs("auditor")).toBe(false);
    expect(canRequestJobs("operator")).toBe(true);
    expect(canReadAudit("auditor")).toBe(true);
    expect(canReadAudit("operator")).toBe(false);
    expect(canEditDevices("automation")).toBe(false);
  });

  it("hints at password problems", () => {
    expect(passwordHint("", "maria")).toBeNull();
    expect(passwordHint("short", "maria")).toBe("At least 12 characters (5 so far)");
    expect(passwordHint("Maria-is-here-2026", "maria")).toBe("Must not contain the username");
    expect(passwordHint("123456789012", "maria")).toBe("Must not be only digits");
    expect(passwordHint("Blue-heron-4417", "maria")).toBeNull();
  });
});
