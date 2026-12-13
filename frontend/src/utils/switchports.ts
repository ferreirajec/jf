import type { SwitchPortConfig, SwitchPortRow } from "../types/api";

/** "trunk 10,20 (native 10)", "trunk all", "access 30", "routed". */
export function portVlans(
  p: Pick<SwitchPortConfig, "mode" | "access_vlan" | "native_vlan" | "allowed_vlans"> | null | undefined,
): string {
  if (!p?.mode) return "";
  if (p.mode === "trunk") {
    const allowed = p.allowed_vlans === "1-4094" ? "all" : p.allowed_vlans || "none";
    return p.native_vlan ? `trunk ${allowed} (native ${p.native_vlan})` : `trunk ${allowed}`;
  }
  if (p.mode === "access") return p.access_vlan ? `access ${p.access_vlan}` : "access";
  return p.mode;
}

/** The ports to show: all, or only those where something is plugged in or disagrees. */
export function filterPorts(rows: SwitchPortRow[], query: string, onlyIssues: boolean): SwitchPortRow[] {
  const q = query.trim().toLowerCase();
  return rows.filter(
    (p) =>
      (!onlyIssues || p.issues.length > 0) &&
      (!q || [p.name, p.neighbor, ...p.hosts, portVlans(p)].some((v) => (v ?? "").toLowerCase().includes(q))),
  );
}

/** How many ports are in each mode, for the section header: "48 ports · 40 access · 6 trunk". */
export function modeSummary(rows: SwitchPortRow[]): string {
  const counts = new Map<string, number>();
  for (const p of rows) counts.set(p.mode ?? "unknown", (counts.get(p.mode ?? "unknown") ?? 0) + 1);
  return [
    `${rows.length} ports`,
    ...["access", "trunk", "routed", "other", "unknown"]
      .filter((m) => counts.has(m))
      .map((m) => `${counts.get(m)} ${m}`),
  ].join(" · ");
}
