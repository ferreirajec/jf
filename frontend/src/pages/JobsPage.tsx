import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { JobStatusBadge } from "../components/JobStatusBadge";
import { api } from "../services/api";
import { ACTIVE_JOB_STATUSES, type JobStatus } from "../types/api";
import { formatDate } from "../utils/format";
import { progressText } from "../utils/jobs";
import { storageJobSummary } from "../utils/storage";
import { canRequestJobs } from "../utils/roles";

type Filter = "all" | "active" | "pending-approval" | "finished";
const FILTERS: { key: Filter; label: string }[] = [
  { key: "all", label: "All" },
  { key: "pending-approval", label: "Awaiting approval" },
  { key: "active", label: "Active" },
  { key: "finished", label: "Finished" },
];

function params(filter: Filter): { status?: JobStatus; active?: boolean } {
  if (filter === "active") return { active: true };
  if (filter === "finished") return { active: false };
  if (filter === "pending-approval") return { status: "pending-approval" };
  return {};
}

export function JobsPage() {
  const [filter, setFilter] = useState<Filter>("all");
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const summary = useQuery({ queryKey: ["jobs", "summary"], queryFn: api.jobSummary });
  const jobs = useQuery({
    queryKey: ["jobs", "list", filter],
    queryFn: () => api.listJobs({ ...params(filter), limit: 100 }),
    // Follow running jobs without a manual refresh.
    refetchInterval: (q) => (q.state.data?.items.some((j) => ACTIVE_JOB_STATUSES.includes(j.status)) ? 3000 : false),
  });

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between">
        <div>
          <h1 className="text-xl font-semibold">Jobs</h1>
          <p className="text-sm text-slate-500">
            Firmware upgrades and storage provisioning. A change runs once someone other than the requester approves it;
            a pre-check (dry run) changes nothing and starts right away.
          </p>
        </div>
        {canRequestJobs(me.data?.role) && (
          <div className="flex shrink-0 gap-2">
            <Link to="/storage" className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100">
              Provision storage
            </Link>
            <Link to="/jobs/new" className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700">
              New upgrade
            </Link>
          </div>
        )}
      </div>

      {!!summary.data?.awaiting_my_approval && (
        <button
          onClick={() => setFilter("pending-approval")}
          className="w-full rounded-lg border-2 border-amber-300 bg-amber-50 p-3 text-left text-sm text-amber-900"
        >
          <strong>{summary.data.awaiting_my_approval}</strong> job
          {summary.data.awaiting_my_approval === 1 ? " is" : "s are"} waiting for your approval.
        </button>
      )}

      <section className="rounded-lg bg-white p-4 shadow">
        <div className="mb-3 flex gap-2" role="group" aria-label="Filter">
          {FILTERS.map((f) => (
            <button
              key={f.key}
              onClick={() => setFilter(f.key)}
              aria-pressed={filter === f.key}
              className={`rounded px-3 py-1 text-sm ${
                filter === f.key ? "bg-slate-900 text-white" : "bg-slate-100 text-slate-700 hover:bg-slate-200"
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
        {jobs.error && <p role="alert" className="text-sm text-red-600">{jobs.error.message}</p>}
        <table className="w-full text-sm">
          <thead className="text-left text-slate-500">
            <tr>
              {["#", "Job", "Status", "Devices", "Requested", "Approved", "Starts"].map((h) => (
                <th key={h} className="py-1 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {jobs.data?.items.length === 0 && (
              <tr><td colSpan={7} className="py-3 text-slate-500">No jobs.</td></tr>
            )}
            {jobs.data?.items.map((j) => (
              <tr key={j.id} className="border-t align-top">
                <td className="py-1.5 text-slate-500">{j.id}</td>
                <td className="py-1.5">
                  <Link to={`/jobs/${j.id}`} className="font-medium text-sky-700 hover:underline">{j.name}</Link>
                  {j.dry_run && <span className="ml-2 rounded bg-slate-100 px-1.5 text-xs text-slate-600">dry run</span>}
                  <div className="font-mono text-xs text-slate-500">
                    {j.kind === "storage-provision" ? storageJobSummary(j.params) : j.params.filename}
                  </div>
                </td>
                <td className="py-1.5">
                  <JobStatusBadge status={j.status} />
                  {j.cancel_requested && j.status === "running" && (
                    <div className="text-xs text-slate-500">cancelling…</div>
                  )}
                </td>
                <td className="py-1.5">{progressText(j)}</td>
                <td className="py-1.5">
                  {j.created_by ?? "—"}
                  <div className="text-xs text-slate-500">{formatDate(j.created_at)}</div>
                </td>
                <td className="py-1.5">{j.approved_by ?? (j.dry_run ? "not needed" : "—")}</td>
                <td className="py-1.5">{j.scheduled_at ? formatDate(j.scheduled_at) : "when approved"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
