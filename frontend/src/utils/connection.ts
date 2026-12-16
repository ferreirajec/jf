import type { ConnectionTest } from "../types/api";

export const METHOD_LABEL: Record<ConnectionTest["method"], string> = { snmp: "SNMP", ssh: "SSH", api: "API" };

/** One line per method: what worked, or the step where it stopped and why. */
export function connectionSummary(r: ConnectionTest): string {
  if (r.ok) {
    // The login says the most (who logged in, and where); SNMP has a single step.
    const step = r.steps.find((s) => s.name === "Login") ?? r.steps[r.steps.length - 1];
    return step ? `OK: ${step.detail}` : "OK";
  }
  const failed = r.steps.find((s) => !s.ok);
  return failed ? `${failed.name} failed: ${failed.detail}` : "Failed";
}
