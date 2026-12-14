import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { JobStatusBadge } from "../components/JobStatusBadge";
import { api } from "../services/api";
import { ACTIVE_JOB_STATUSES, type JobAction, type JobDetail } from "../types/api";
import { formatDate } from "../utils/format";
import { API_UPGRADE_PLATFORMS, formatBytes, progressText, upgradeStepLabels } from "../utils/jobs";
import { STORAGE_STEP_LABELS, formatCapacity } from "../utils/storage";

const OPERATION_LABELS: Record<string, string> = {
  "create-volume": "create volume",
  "resize-volume": "resize volume",
  "delete-volume": "delete volume",
};

const EVENT_LABELS: Record<string, string> = {
  created: "requested",
  "auto-approved": "approval not needed",
  approved: "approved",
  rejected: "rejected",
  cancelled: "cancelled",
  "cancel-requested": "asked to cancel",
  queued: "queued",
  started: "started",
  finished: "finished",
  expired: "window missed",
  interrupted: "interrupted",
};

function Info({ label, value, mono }: { label: string; value: React.ReactNode; mono?: boolean }) {
  return (
    <div>
      <dt className="text-slate-500">{label}</dt>
      <dd className={mono ? "break-all font-mono text-xs" : ""}>{value ?? "—"}</dd>
    </div>
  );
}

export function JobDetailPage() {
  const id = Number(useParams().id);
  const qc = useQueryClient();
  const job = useQuery({
    queryKey: ["jobs", id],
    queryFn: () => api.getJob(id),
    refetchInterval: (q) => (q.state.data && ACTIVE_JOB_STATUSES.includes(q.state.data.status) ? 2000 : false),
  });
  const act = useMutation({
    mutationFn: ({ action, comment }: { action: JobAction; comment?: string }) =>
      action === "approve"
        ? api.approveJob(id, comment)
        : action === "reject"
          ? api.rejectJob(id, comment ?? "")
          : api.cancelJob(id, comment),
    onSuccess: (data: JobDetail) => {
      qc.setQueryData(["jobs", id], data);
      qc.invalidateQueries({ queryKey: ["jobs"] });
    },
  });

  if (job.error) return <p role="alert" className="text-red-600">{job.error.message}</p>;
  if (!job.data) return <p className="text-slate-500">Loading…</p>;
  const j = job.data;
  const p = j.params;
  const storage = j.kind === "storage-provision";
  const api_update = API_UPGRADE_PLATFORMS.includes(p.platform ?? "");
  const steps = storage ? STORAGE_STEP_LABELS : upgradeStepLabels(p.platform);

  function onAction(action: JobAction) {
    if (action === "reject") {
      const reason = prompt("Why is this job rejected?");
      if (reason && reason.trim().length >= 3) act.mutate({ action, comment: reason.trim() });
      return;
    }
    if (action === "cancel") {
      const running = j.status === "running";
      const stopText = storage
        ? "Stop the job? It stops before the change if it has not started it yet."
        : "Stop the job? The device in progress finishes its current step.";
      if (!confirm(running ? stopText : "Cancel this job?")) return;
      return act.mutate({ action });
    }
    act.mutate({ action, comment: prompt("Comment (optional)") ?? undefined });
  }

  return (
    <div className="space-y-6">
      <div>
        <Link to="/jobs" className="text-sm text-sky-700 hover:underline">← Jobs</Link>
        <div className="flex items-center justify-between">
          <h1 className="flex items-center gap-3 text-xl font-semibold">
            {j.name}
            <JobStatusBadge status={j.status} />
            {j.dry_run && <span className="rounded bg-slate-100 px-1.5 text-xs font-normal text-slate-600">dry run</span>}
          </h1>
          <div className="flex gap-2">
            {j.actions.includes("approve") && (
              <button onClick={() => onAction("approve")} disabled={act.isPending} className="rounded bg-emerald-700 px-3 py-1 text-sm text-white hover:bg-emerald-600">
                Approve
              </button>
            )}
            {j.actions.includes("reject") && (
              <button onClick={() => onAction("reject")} disabled={act.isPending} className="rounded bg-red-700 px-3 py-1 text-sm text-white hover:bg-red-600">
                Reject
              </button>
            )}
            {j.actions.includes("cancel") && (
              <button onClick={() => onAction("cancel")} disabled={act.isPending} className="rounded border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100">
                {j.status === "running" ? "Stop" : "Cancel job"}
              </button>
            )}
          </div>
        </div>
        {act.error && <p role="alert" className="text-sm text-red-600">{act.error.message}</p>}
        {j.status === "pending-approval" && !j.actions.includes("approve") && (
          <p className="text-sm text-amber-700">Waiting for an admin or engineer other than {j.created_by} to approve.</p>
        )}
        {j.cancel_requested && j.status === "running" && (
          <p className="text-sm text-slate-600">Stopping: devices not started yet will be cancelled.</p>
        )}
      </div>

      <section className="rounded-lg bg-white p-4 shadow">
        {storage ? (
          <dl className="grid grid-cols-4 gap-x-6 gap-y-3 text-sm">
            <Info label="Operation" value={OPERATION_LABELS[p.operation] ?? p.operation} />
            <Info label="Volume" value={`${p.svm}/${p.name}`} mono />
            {p.operation !== "delete-volume" && <Info label={p.operation === "resize-volume" ? "New size" : "Size"} value={formatCapacity(p.size_bytes)} />}
            {p.operation === "create-volume" && <Info label="Aggregate" value={p.pool} />}
            {p.operation === "create-volume" && (
              <Info
                label="Access"
                value={
                  p.protocol === "nfs"
                    ? `NFS export /${p.name} for ${p.nfs_clients.join(", ")}`
                    : p.protocol === "iscsi"
                      ? `iSCSI LUN of ${formatCapacity(p.lun_size_bytes)} (${p.os_type}) for ${p.initiators.join(", ")}`
                      : "none"
                }
              />
            )}
            <Info label="Platform" value={p.platform} />
            <Info label="Requested" value={`${j.created_by ?? "—"} · ${formatDate(j.created_at)}`} />
            <Info label="Approved" value={j.approved_by ? `${j.approved_by} · ${formatDate(j.approved_at)}` : j.dry_run ? "not needed" : "—"} />
            <Info label="Start" value={j.scheduled_at ? formatDate(j.scheduled_at) : "when approved"} />
            <Info label="Window ends" value={j.window_end ? formatDate(j.window_end) : "—"} />
            {j.comment && (
              <div className="col-span-4">
                <Info label="Comment" value={j.comment} />
              </div>
            )}
          </dl>
        ) : (
          <dl className="grid grid-cols-4 gap-x-6 gap-y-3 text-sm">
            <Info label="Image" value={`${p.vendor} ${p.version} (${p.platform})`} />
            <Info label="File" value={p.filename} mono />
            <Info label="Size" value={formatBytes(p.size_bytes)} />
            <Info label="MD5" value={p.md5} mono />
            <Info
              label="Source"
              value={p.platform === "hpe_nimble" ? "HPE InfoSight" : (p.source_url ?? "already on the devices")}
              mono
            />
            <Info
              label={api_update ? "Update" : "Reload"}
              value={j.dry_run ? "no (dry run)" : p.reload ? "yes" : api_update ? "no, download and checks only" : "no, staged only"}
            />
            <Info label="Devices at a time" value={j.concurrency} />
            <Info label="Stop after failures" value={j.max_failures || "never"} />
            <Info label="Requested" value={`${j.created_by ?? "—"} · ${formatDate(j.created_at)}`} />
            <Info label="Approved" value={j.approved_by ? `${j.approved_by} · ${formatDate(j.approved_at)}` : j.dry_run ? "not needed" : "—"} />
            <Info label="Start" value={j.scheduled_at ? formatDate(j.scheduled_at) : "when approved"} />
            <Info label="Window ends" value={j.window_end ? formatDate(j.window_end) : "—"} />
            {p.copy_vrf && <Info label="Copy VRF" value={p.copy_vrf} />}
            {j.comment && (
              <div className="col-span-4">
                <Info label="Comment" value={j.comment} />
              </div>
            )}
          </dl>
        )}
      </section>

      <section className="rounded-lg bg-white p-4 shadow">
        <div className="mb-3 flex items-baseline justify-between">
          <h2 className="font-medium">{storage ? "Array" : "Devices"}</h2>
          <span className="text-sm text-slate-500">{progressText(j)}</span>
        </div>
        <div className="space-y-2">
          {j.targets.map((t) => (
            <details key={t.id} className="rounded border border-slate-200" open={j.targets.length === 1 || t.status === "running" || t.status === "failed"}>
              <summary className="flex cursor-pointer flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2 text-sm">
                <span className="w-40 font-medium">
                  {t.device_id ? (
                    <Link to={`/devices/${t.device_id}`} className="text-sky-700 hover:underline">{t.hostname}</Link>
                  ) : (
                    t.hostname
                  )}
                </span>
                <JobStatusBadge status={t.status} />
                {t.status === "running" && t.step && <span className="text-sky-700">{steps[t.step] ?? t.step}…</span>}
                {!storage && (
                  <span className="text-slate-600">
                    {t.version_before ?? "—"}
                    {t.version_after && t.version_after !== t.version_before && (
                      <> → <strong>{t.version_after}</strong></>
                    )}
                  </span>
                )}
                <span className={`flex-1 ${t.status === "failed" ? "text-red-700" : "text-slate-600"}`}>{t.message}</span>
                <span className="text-xs text-slate-500">{formatDate(t.finished_at ?? t.started_at)}</span>
              </summary>
              {t.log ? (
                <pre className="max-h-96 overflow-auto border-t bg-slate-900 p-3 text-xs leading-relaxed text-slate-100">{t.log}</pre>
              ) : (
                <p className="border-t px-3 py-2 text-xs text-slate-500">No commands sent yet.</p>
              )}
            </details>
          ))}
        </div>
      </section>

      <section className="rounded-lg bg-white p-4 shadow">
        <h2 className="mb-3 font-medium">History</h2>
        <ol className="space-y-1 text-sm">
          {j.events.map((e) => (
            <li key={e.id} className="flex gap-3">
              <span className="w-40 shrink-0 text-slate-500">{formatDate(e.created_at)}</span>
              <span>
                <strong>{EVENT_LABELS[e.action] ?? e.action}</strong>
                {e.username && <> by {e.username}</>}
                {e.detail && <span className="text-slate-600"> — {e.detail}</span>}
              </span>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
