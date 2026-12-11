import type { ComplianceStatus } from "../types/api";

const styles: Record<ComplianceStatus, string> = {
  compliant: "bg-emerald-100 text-emerald-800",
  "non-compliant": "bg-red-100 text-red-800",
  unknown: "bg-amber-100 text-amber-800",
  "no-baseline": "bg-slate-200 text-slate-700",
};

export const complianceLabel: Record<ComplianceStatus, string> = {
  compliant: "compliant",
  "non-compliant": "non-compliant",
  unknown: "firmware unknown",
  "no-baseline": "no baseline",
};

export function ComplianceBadge({ status }: { status: ComplianceStatus }) {
  return (
    <span className={`inline-block whitespace-nowrap rounded px-2 py-0.5 text-xs font-medium ${styles[status]}`}>
      {complianceLabel[status]}
    </span>
  );
}
