import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AlertTable } from "../components/AlertTable";
import { api } from "../services/api";
import { ALERT_CATEGORIES, type AlertCategory } from "../types/api";
import { CATEGORY_LABELS } from "../utils/alerts";
import { canRequestJobs } from "../utils/roles";

type Filter = "active" | "resolved" | "all";
const FILTERS: { key: Filter; label: string }[] = [
  { key: "active", label: "Active" },
  { key: "resolved", label: "Resolved" },
  { key: "all", label: "All" },
];

export function AlertsPage() {
  const [filter, setFilter] = useState<Filter>("active");
  const [category, setCategory] = useState<AlertCategory | "">("");
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const admin = me.data?.role === "admin";
  const summary = useQuery({ queryKey: ["alerts", "summary"], queryFn: api.alertSummary });
  const alerts = useQuery({
    queryKey: ["alerts", "list", filter, category],
    queryFn: () => api.listAlerts({ status: filter, category: category || undefined }),
    refetchInterval: 30_000,
  });
  const evaluate = useMutation({
    mutationFn: api.evaluateAlerts,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["alerts"] }),
  });

  const s = summary.data;
  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between">
        <div>
          <h1 className="text-xl font-semibold">Alerts</h1>
          <p className="text-sm text-slate-500">
            Unreachable devices, sensors in warning or critical, firmware outside the baseline, storage aggregates above the
            usage limit, failed jobs and jobs waiting for approval. Checked every minute; an alert resolves by itself when its
            condition clears.
          </p>
        </div>
        {admin && (
          <div className="flex shrink-0 gap-2">
            <Link to="/notifications" className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100">
              Notification channels
            </Link>
            <button
              type="button"
              onClick={() => evaluate.mutate()}
              disabled={evaluate.isPending}
              className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 disabled:opacity-50"
            >
              {evaluate.isPending ? "Checking…" : "Check now"}
            </button>
          </div>
        )}
      </div>
      {evaluate.data && (
        <p role="status" className="text-sm text-slate-600">
          {evaluate.data.opened} new, {evaluate.data.escalated} worse, {evaluate.data.resolved} resolved;{" "}
          {evaluate.data.notifications} notification(s) sent.
        </p>
      )}

      {s && (
        <div className="grid grid-cols-4 gap-4">
          {[
            ["Critical", s.critical, "text-red-700"],
            ["Warning", s.warning, "text-amber-700"],
            ["Info", s.info, "text-slate-700"],
            ["Not acknowledged", s.open, "text-slate-700"],
          ].map(([label, value, color]) => (
            <div key={label as string} className="rounded-lg bg-white p-4 shadow">
              <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
              <div className={`mt-1 text-2xl font-semibold ${color}`}>{value}</div>
            </div>
          ))}
        </div>
      )}

      <section className="rounded-lg bg-white p-4 shadow">
        <div className="mb-3 flex items-center justify-between">
          <div className="flex gap-1">
            {FILTERS.map((f) => (
              <button
                key={f.key}
                type="button"
                onClick={() => setFilter(f.key)}
                className={`rounded px-3 py-1 text-sm ${filter === f.key ? "bg-slate-900 text-white" : "hover:bg-slate-100"}`}
              >
                {f.label}
              </button>
            ))}
          </div>
          <label className="text-sm">
            <span className="mr-2 text-slate-500">Category</span>
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value as AlertCategory | "")}
              className="rounded border border-slate-300 px-2 py-1"
            >
              <option value="">all</option>
              {ALERT_CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {CATEGORY_LABELS[c]}
                </option>
              ))}
            </select>
          </label>
        </div>
        {alerts.error && <p className="text-sm text-red-600">{alerts.error.message}</p>}
        {alerts.data && alerts.data.items.length === 0 ? (
          <p className="py-6 text-center text-sm text-slate-500">
            {filter === "active" ? "No active alerts." : "No alerts."}
          </p>
        ) : (
          alerts.data && <AlertTable alerts={alerts.data.items} canAct={canRequestJobs(me.data?.role)} />
        )}
      </section>
    </div>
  );
}
