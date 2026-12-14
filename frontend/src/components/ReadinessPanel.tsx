import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../services/api";
import type { ReadinessStatus } from "../types/api";
import { formatDate } from "../utils/format";
import { readinessHistory } from "../utils/storage";

const STATUS_STYLE: Record<ReadinessStatus, string> = {
  ok: "bg-emerald-100 text-emerald-800",
  info: "bg-slate-100 text-slate-700",
  warning: "bg-amber-100 text-amber-800",
  error: "bg-red-100 text-red-800",
};

/** Read-only checks of an ONTAP cluster before an update: HA, paths, LIFs, aggregates... */
const WHAT_IS_READ: Record<string, string> = {
  netapp_ontap:
    "Reads HA and takeover/giveback, aggregates, LIFs and failover, SAN paths through both nodes, disks, SMB, SnapMirror, recent alerts and AutoSupport.",
  hpe_nimble:
    "Reads the group and its arrays, controllers (active and standby) and their hardware, shelves, pools, volumes, data and FC ports on both controllers, FC host logins through both, SAN fabrics and open alarms.",
  hpe_alletra:
    "Reads the nodes, host ports and their persistent-port partners, CPGs, volumes, host paths through both nodes of a pair and SAN fabrics. The OS itself is updated through the Service Processor / SSMC or DSCC.",
};

export function ReadinessPanel({ deviceId, platform }: { deviceId: number; platform?: string | null }) {
  const qc = useQueryClient();
  const last = useQuery({
    queryKey: ["storage", "readiness", deviceId],
    queryFn: () => api.lastStorageReadiness(deviceId),
  });
  const check = useMutation({
    mutationFn: () => api.storageReadiness(deviceId),
    onSuccess: (report) => qc.setQueryData(["storage", "readiness", deviceId], report),
    // A failed check is stored too: refresh so the card and the panel show it.
    onSettled: (_report, error) => {
      qc.invalidateQueries({ queryKey: ["storage", "summary"] });
      qc.invalidateQueries({ queryKey: ["storage", "readiness-history", deviceId] });
      if (error) qc.invalidateQueries({ queryKey: ["storage", "readiness", deviceId] });
    },
  });
  const r = last.data;
  const [showHistory, setShowHistory] = useState(false);
  const history = useQuery({
    queryKey: ["storage", "readiness-history", deviceId],
    queryFn: () => api.storageReadinessHistory(deviceId),
    enabled: showHistory,
  });
  const rows = readinessHistory(history.data ?? []);
  return (
    <div className="mt-4 border-t pt-3">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h3 className="text-sm font-medium">Upgrade readiness</h3>
          <p className="text-xs text-slate-500">
            {WHAT_IS_READ[platform ?? "netapp_ontap"] ?? WHAT_IS_READ.netapp_ontap} Changes nothing on the array.
          </p>
        </div>
        <button
          type="button"
          onClick={() => check.mutate()}
          disabled={check.isPending}
          className="shrink-0 rounded border border-sky-700 px-3 py-1.5 text-sm text-sky-700 hover:bg-sky-50 disabled:opacity-50"
        >
          {check.isPending ? "Checking…" : r ? "Check again" : "Check upgrade readiness"}
        </button>
      </div>
      {check.error && (
        <p role="alert" className="mt-2 text-sm text-red-600">
          {check.error.message}
        </p>
      )}
      {r?.failure && !check.error && (
        <p role="alert" className="mt-2 text-sm text-red-600">
          The last check could not read the array ({formatDate(r.checked_at)}): {r.failure}
        </p>
      )}
      {r && !r.failure && (
        <div className="mt-3">
          <p
            role="status"
            className={`mb-2 rounded px-3 py-2 text-sm font-medium ${
              r.ready
                ? r.checks.some((c) => c.status === "warning")
                  ? "bg-amber-50 text-amber-900"
                  : "bg-emerald-50 text-emerald-900"
                : "bg-red-50 text-red-900"
            }`}
          >
            {r.ready ? "Ready for the update" : "Not ready for the update"}: {r.summary}
            <span className="ml-2 font-normal text-slate-500">
              ({r.trigger === "scheduled" ? "scheduled check" : "checked"} {formatDate(r.checked_at)})
            </span>
          </p>
          <table className="w-full text-sm">
            <tbody>
              {r.checks.map((c, i) => (
                <tr key={i} className="border-t align-top">
                  <td className="w-36 py-1.5 font-medium">{c.area}</td>
                  <td className="w-20 py-1.5">
                    <span className={`rounded px-1.5 py-0.5 text-xs ${STATUS_STYLE[c.status] ?? ""}`}>{c.status}</span>
                  </td>
                  <td className="py-1.5 text-slate-700">{c.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {r && (
        <details className="mt-3 text-sm" onToggle={(e) => setShowHistory(e.currentTarget.open)}>
          <summary className="cursor-pointer text-slate-600">History</summary>
          {history.isLoading && <p className="mt-2 text-slate-500">Loading…</p>}
          {history.error && (
            <p role="alert" className="mt-2 text-red-600">
              {history.error.message}
            </p>
          )}
          {rows.length > 0 && (
            <table className="mt-2 w-full">
              <tbody>
                {rows.map((h, i) => (
                  <tr key={i} className="border-t align-top">
                    <td className="w-44 py-1.5 text-slate-600">{formatDate(h.checkedAt)}</td>
                    <td className="w-20 py-1.5 text-slate-500">{h.trigger}</td>
                    <td className="w-44 py-1.5">
                      <span title={h.badge.title} className={`rounded px-1.5 py-0.5 text-xs ${h.badge.style}`}>
                        {h.badge.label}
                      </span>
                      {h.changed && <span className="ml-1.5 text-xs font-medium text-sky-700">changed</span>}
                    </td>
                    <td className="py-1.5 text-slate-700">{h.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </details>
      )}
    </div>
  );
}
