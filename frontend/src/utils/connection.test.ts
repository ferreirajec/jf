import { describe, expect, it } from "vitest";
import type { ConnectionTest } from "../types/api";
import { connectionSummary } from "./connection";

const base: ConnectionTest = { method: "ssh", credential: "c", target: "10.0.0.1:22", ok: true, steps: [], duration_ms: 5 };

describe("connectionSummary", () => {
  it("shows the login when it worked", () => {
    const r = {
      ...base,
      steps: [
        { name: "TCP port", ok: true, detail: "open" },
        { name: "Login", ok: true, detail: "logged in as admin, prompt sw1#" },
        { name: "Enable mode", ok: true, detail: "sw1#" },
      ],
    };
    expect(connectionSummary(r)).toBe("OK: logged in as admin, prompt sw1#");
  });

  it("shows the step that failed", () => {
    const r = {
      ...base,
      ok: false,
      steps: [
        { name: "TCP port", ok: true, detail: "open" },
        { name: "SSH handshake", ok: false, detail: "Incompatible ssh peer (no acceptable kex algorithm)" },
      ],
    };
    expect(connectionSummary(r)).toBe("SSH handshake failed: Incompatible ssh peer (no acceptable kex algorithm)");
  });

  it("copes with no steps", () => {
    expect(connectionSummary({ ...base, ok: false })).toBe("Failed");
  });
});
