import { describe, expect, it } from "vitest";
import { formatBytes, localInputToIso, progressText } from "./jobs";

describe("progressText", () => {
  it("counts finished devices and lists problems", () => {
    expect(progressText({ target_count: 3, target_status: { succeeded: 1, failed: 1, running: 1 } })).toBe(
      "2/3 done · 1 running · 1 failed",
    );
    expect(progressText({ target_count: 2, target_status: { pending: 2 } })).toBe("0/2 done");
  });
});

describe("formatBytes", () => {
  it("uses decimal units", () => {
    expect(formatBytes(1_002_334_208)).toBe("1.0 GB");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(null)).toBe("—");
  });
});

describe("localInputToIso", () => {
  it("converts local input to UTC ISO and ignores blanks", () => {
    expect(localInputToIso("")).toBeNull();
    expect(localInputToIso("2026-12-20T22:30")).toBe(new Date(2026, 11, 20, 22, 30).toISOString());
  });
});
