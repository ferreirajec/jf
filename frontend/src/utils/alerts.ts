import type { AlertCategory, AlertSeverity, AlertSummary } from "../types/api";

export const CATEGORY_LABELS: Record<AlertCategory, string> = {
  reachability: "Reachability",
  health: "Health",
  compliance: "Firmware compliance",
  capacity: "Storage capacity",
  san: "SAN fabrics",
  hci: "HCI (SimpliVity)",
  vlan: "VLANs (host vs switch)",
  readiness: "Upgrade readiness",
  job: "Jobs",
};

export const SEVERITY_STYLE: Record<AlertSeverity, string> = {
  critical: "bg-red-100 text-red-800",
  warning: "bg-amber-100 text-amber-800",
  info: "bg-slate-100 text-slate-700",
};

/** The badge of the navigation bar: the most severe active alerts, or nothing. */
export function navBadge(s: AlertSummary | undefined): { count: number; severity: AlertSeverity } | null {
  if (!s) return null;
  if (s.critical) return { count: s.critical, severity: "critical" };
  if (s.warning) return { count: s.warning, severity: "warning" };
  return null;
}
