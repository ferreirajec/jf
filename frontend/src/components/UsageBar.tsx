import { usageColor, usagePercent } from "../utils/storage";

/** Used space as a bar, with a line at the provisioning limit. */
export function UsageBar({ used, size, limit }: { used: number | null; size: number | null; limit: number }) {
  const pct = usagePercent(used, size);
  return (
    <div className="flex items-center gap-2" title={pct != null ? `${pct}% used` : undefined}>
      <div className="relative h-2 w-full min-w-24 overflow-hidden rounded bg-slate-200">
        <div className={`h-2 ${usageColor(pct, limit)}`} style={{ width: `${Math.min(pct ?? 0, 100)}%` }} />
        <div className="absolute top-0 h-2 w-px bg-slate-600" style={{ left: `${limit}%` }} />
      </div>
      <span className="w-12 text-right text-xs tabular-nums text-slate-600">
        {pct != null ? `${Math.round(pct)}%` : "—"}
      </span>
    </div>
  );
}
