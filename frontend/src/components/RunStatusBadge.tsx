import type { RunStatus } from "../types/api";

const styles: Record<RunStatus, string> = {
  pending: "bg-slate-200 text-slate-700",
  running: "bg-sky-100 text-sky-800",
  success: "bg-emerald-100 text-emerald-800",
  failed: "bg-red-100 text-red-800",
};

export function RunStatusBadge({ status }: { status: RunStatus }) {
  return (
    <span className={`inline-block rounded px-2 py-0.5 text-xs font-medium ${styles[status]}`}>
      {status}
    </span>
  );
}
