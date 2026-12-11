import type { DeviceStatus } from "../types/api";

const styles: Record<DeviceStatus, string> = {
  online: "bg-emerald-100 text-emerald-800",
  unreachable: "bg-red-100 text-red-800",
  maintenance: "bg-amber-100 text-amber-800",
  unknown: "bg-slate-200 text-slate-700",
};

export function StatusBadge({ status }: { status: DeviceStatus }) {
  return (
    <span className={`inline-block rounded px-2 py-0.5 text-xs font-medium ${styles[status]}`}>
      {status}
    </span>
  );
}
