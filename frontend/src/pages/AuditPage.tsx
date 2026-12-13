import { useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { api } from "../services/api";
import type { AuditFilters, AuditOutcome } from "../types/api";
import { actionLabel, detailSummary, localToIso, OUTCOME_STYLES, targetLabel } from "../utils/audit";
import { canReadAudit } from "../utils/roles";

const PAGE = 50;
const TARGET_TYPES = [
  "devices",
  "credentials",
  "jobs",
  "firmware/images",
  "firmware/baselines",
  "storage/systems",
  "san/switches",
  "alerts",
  "notification-channels",
  "auth/users",
  "auth",
  "topology",
];

const input = "mt-1 block rounded border border-slate-300 px-2 py-1";

export function AuditPage() {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [form, setForm] = useState({ q: "", user: "", action: "", outcome: "", target_type: "", since: "", until: "" });
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<number | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const filters: AuditFilters = {
    q: form.q.trim() || undefined,
    user: form.user.trim() || undefined,
    action: form.action || undefined,
    outcome: (form.outcome || undefined) as AuditOutcome | undefined,
    target_type: form.target_type || undefined,
    since: localToIso(form.since),
    until: localToIso(form.until),
  };
  const allowed = canReadAudit(me.data?.role);
  const events = useQuery({
    queryKey: ["audit", filters, offset],
    queryFn: () => api.listAudit(filters, PAGE, offset),
    enabled: allowed,
    refetchInterval: 30_000,
  });
  const actions = useQuery({ queryKey: ["audit", "actions"], queryFn: api.auditActions, enabled: allowed });

  if (me.data && !allowed) {
    return <p className="text-sm text-slate-500">The audit trail is for administrators and auditors.</p>;
  }

  const set = (key: keyof typeof form) => (e: { target: { value: string } }) => {
    setForm({ ...form, [key]: e.target.value });
    setOffset(0);
  };
  const total = events.data?.total ?? 0;

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between">
        <div>
          <h1 className="text-xl font-semibold">Audit trail</h1>
          <p className="text-sm text-slate-500">
            Every change made through the API or the interface — who, when, from where, on what, and whether it worked or
            was refused — plus logins. Passwords, keys, communities and webhook URLs are masked. Reading is not recorded.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            setExportError(null);
            api.exportAudit(filters).catch((e: Error) => setExportError(e.message));
          }}
          className="shrink-0 rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
        >
          Export CSV
        </button>
      </div>
      {exportError && <p role="alert" className="text-sm text-red-600">{exportError}</p>}

      <section className="rounded-lg bg-white p-4 shadow">
        <div className="mb-4 flex flex-wrap items-end gap-3 text-sm">
          <label>
            Search
            <input className={`${input} w-56`} value={form.q} onChange={set("q")} placeholder="target, path, user…" />
          </label>
          <label>
            User
            <input className={`${input} w-36`} value={form.user} onChange={set("user")} />
          </label>
          <label>
            Action
            <select className={`${input} w-48`} value={form.action} onChange={set("action")}>
              <option value="">all</option>
              {actions.data?.map((a) => (
                <option key={a} value={a}>
                  {actionLabel(a)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Result
            <select className={`${input} w-32`} value={form.outcome} onChange={set("outcome")}>
              <option value="">all</option>
              <option value="success">success</option>
              <option value="failure">failure</option>
              <option value="denied">denied</option>
            </select>
          </label>
          <label>
            Object
            <select className={`${input} w-44`} value={form.target_type} onChange={set("target_type")}>
              <option value="">all</option>
              {TARGET_TYPES.map((t) => (
                <option key={t}>{t}</option>
              ))}
            </select>
          </label>
          <label>
            From
            <input type="datetime-local" className={input} value={form.since} onChange={set("since")} />
          </label>
          <label>
            To
            <input type="datetime-local" className={input} value={form.until} onChange={set("until")} />
          </label>
        </div>

        {events.error && <p className="text-sm text-red-600">{events.error.message}</p>}
        {events.data && events.data.items.length === 0 ? (
          <p className="py-6 text-center text-sm text-slate-500">No events.</p>
        ) : (
          <table className="w-full text-left text-sm">
            <thead className="border-b text-xs uppercase text-slate-500">
              <tr>
                <th className="py-2">When</th>
                <th>User</th>
                <th>Action</th>
                <th>Object</th>
                <th>Result</th>
                <th>Details</th>
                <th>Source</th>
              </tr>
            </thead>
            <tbody>
              {events.data?.items.map((e) => (
                <Fragment key={e.id}>
                  <tr
                    className="cursor-pointer border-b align-top hover:bg-slate-50"
                    onClick={() => setOpen(open === e.id ? null : e.id)}
                  >
                    <td className="whitespace-nowrap py-2">{new Date(e.at).toLocaleString()}</td>
                    <td>
                      {e.username ?? <span className="text-slate-400">anonymous</span>}
                      {e.role && <div className="text-xs text-slate-500">{e.role}</div>}
                    </td>
                    <td>{actionLabel(e.action)}</td>
                    <td>{targetLabel(e)}</td>
                    <td>
                      <span className={`rounded px-2 py-0.5 text-xs font-medium ${OUTCOME_STYLES[e.outcome]}`}>
                        {e.outcome} {e.status_code}
                      </span>
                    </td>
                    <td className="max-w-md truncate text-slate-600">{detailSummary(e.detail)}</td>
                    <td className="font-mono text-xs">{e.source_ip}</td>
                  </tr>
                  {open === e.id && (
                    <tr className="border-b bg-slate-50">
                      <td colSpan={7} className="p-3">
                        <div className="mb-2 font-mono text-xs">
                          {e.method} {e.path} · request {e.request_id ?? "—"} · {e.user_agent ?? ""}
                        </div>
                        <pre className="overflow-x-auto whitespace-pre-wrap text-xs">
                          {JSON.stringify(e.detail ?? {}, null, 2)}
                        </pre>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        )}

        {total > PAGE && (
          <div className="mt-3 flex items-center justify-between text-sm">
            <span className="text-slate-500">
              {offset + 1}–{Math.min(offset + PAGE, total)} of {total}
            </span>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE))}
                className="rounded border px-3 py-1 disabled:opacity-40"
              >
                Newer
              </button>
              <button
                type="button"
                disabled={offset + PAGE >= total}
                onClick={() => setOffset(offset + PAGE)}
                className="rounded border px-3 py-1 disabled:opacity-40"
              >
                Older
              </button>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
