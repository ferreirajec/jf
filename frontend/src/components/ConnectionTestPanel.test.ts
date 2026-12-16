import { describe, expect, it } from "vitest";
import { resultTone, stepMark } from "./ConnectionTestPanel";
import type { ConnectionResult } from "../types/api";

const step = (ok: boolean, warning = false) => ({
  name: "s",
  ok,
  detail: "",
  warning,
});
const result = (ok: boolean, steps = [step(ok)]): ConnectionResult => ({
  protocol: "ssh",
  ok,
  steps,
  hint: null,
  elapsed_ms: 10,
});

describe("connection test", () => {
  it("marks steps", () => {
    expect(stepMark(step(true)).mark).toBe("✓");
    expect(stepMark(step(true, true)).mark).toBe("!");
    expect(stepMark(step(false)).mark).toBe("✗");
  });

  it("colours a protocol by its worst step", () => {
    expect(resultTone(result(true))).toContain("green");
    expect(resultTone(result(true, [step(true), step(true, true)]))).toContain(
      "amber",
    );
    expect(resultTone(result(false))).toContain("red");
  });
});
