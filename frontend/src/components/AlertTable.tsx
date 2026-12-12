import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import type { Alert } from "../types/api";
import { CATEGORY_LABELS, SEVERITY_STYLE } from "../utils/alerts";
import { formatDate } from "../utils/format";

/** Alerts with their actions: acknowledge an open alert, resolve a failed job's. */
export function AlertTable({ alerts, canAct, showDevice = true }: { alerts: Alert[]; canAct: boolean; showDevice?: boolean }) {
  const qc = useQueryClient();
  const done = () => qc.invalidateQueries({ queryKey: ["alerts"] });
  const ack = useMutation({ mutationFn: api.acknowledgeAlert, onSuccess: done });
  const resolve = useMutation({ mutationFn: api.resolveAlert, onSuccess: done });
  const error = ack.error ?? resolve.error;

  return (
    <>
      {error && (
        <p role="alert" className="mb-2 text-sm text-red-600">
          {error.message}
        </p>
      )}
      <table className="w-full text-sm">
        <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
          <tr>
            <th className="w-24 py-2">Severity</th>
            <th className="py-2">Alert</th>
            <th className="w-36 py-2">Category</th>
            <th className="w-44 py-2">Since</th>
            <th className="w-44 py-2">Status</th>
            {canAct && <th className="w-28 py-2" />}
          </tr>
        </thead>
        <tbody>
          {alerts.map((a) => (
            <tr key={a.id} className={`border-t align-top ${a.status === "resolved" ? "text-slate-500" : ""}`}>
              <td className="py-2">
                <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${SEVERITY_STYLE[a.severity]}`}>{a.severity}</span>
              </td>
              <td className="py-2">
                <div className="font-medium">
                  {a.title}
                  {showDevice && a.device_id != null && (
                    <Link to={`/devices/${a.device_id}`} className="ml-2 text-xs font-normal text-sky-700 hover:underline">
                      device →
                    </Link>
                  )}
                  {a.job_id != null && (
                    <Link to={`/jobs/${a.job_id}`} className="ml-2 text-xs font-normal text-sky-700 hover:underline">
                      job →
                    </Link>
                  )}
                </div>
                {a.detail && <div className="text-slate-600">{a.detail}</div>}
              </td>
              <td className="py-2 text-slate-600">{CATEGORY_LABELS[a.category] ?? a.category}</td>
              <td className="py-2 text-slate-600">{formatDate(a.first_seen_at)}</td>
              <td className="py-2 text-slate-600">
                {a.status === "acknowledged"
                  ? `acknowledged by ${a.acknowledged_by}`
                  : a.status === "resolved"
                    ? `resolved ${a.resolved_by ? `by ${a.resolved_by}` : "by itself"}, ${formatDate(a.resolved_at)}`
                    : "open"}
              </td>
              {canAct && (
                <td className="py-2 text-right">
                  {a.status === "open" && (
                    <button
                      type="button"
                      onClick={() => ack.mutate(a.id)}
                      className="rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100"
                    >
                      Acknowledge
                    </button>
                  )}
                  {a.can_resolve && (
                    <button
                      type="button"
                      onClick={() => resolve.mutate(a.id)}
                      className="ml-1 mt-1 rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100"
                    >
                      Resolve
                    </button>
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
