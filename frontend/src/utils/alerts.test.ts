import { describe, expect, it } from "vitest";
import { navBadge } from "./alerts";

describe("navBadge", () => {
  it("shows the most severe active alerts", () => {
    expect(navBadge({ critical: 2, warning: 5, info: 1, open: 8 })).toEqual({ count: 2, severity: "critical" });
    expect(navBadge({ critical: 0, warning: 5, info: 1, open: 6 })).toEqual({ count: 5, severity: "warning" });
  });
  it("shows nothing for information only", () => {
    expect(navBadge({ critical: 0, warning: 0, info: 3, open: 3 })).toBeNull();
    expect(navBadge(undefined)).toBeNull();
  });
});
