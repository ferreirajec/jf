import type { SensorStatus } from "../types/api";

const styles: Record<SensorStatus, string> = {
  ok: "bg-emerald-100 text-emerald-800",
  warning: "bg-amber-100 text-amber-800",
  critical: "bg-red-100 text-red-800",
  unknown: "bg-slate-200 text-slate-700",
  "not-present": "bg-slate-100 text-slate-500",
};

export function HealthBadge({ status }: { status: SensorStatus }) {
  return (
    <span className={`inline-block rounded px-2 py-0.5 text-xs font-medium ${styles[status] ?? styles.unknown}`}>
      {status}
    </span>
  );
}
