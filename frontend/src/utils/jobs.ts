import type { Job, JobStatus, TargetStatus } from "../types/api";

export const jobStatusLabel: Record<JobStatus, string> = {
  "pending-approval": "awaiting approval",
  scheduled: "scheduled",
  queued: "queued",
  running: "running",
  succeeded: "succeeded",
  failed: "failed",
  cancelled: "cancelled",
  rejected: "rejected",
};

export const STATUS_STYLES: Record<JobStatus | TargetStatus, string> = {
  "pending-approval": "bg-amber-100 text-amber-800",
  scheduled: "bg-violet-100 text-violet-800",
  queued: "bg-slate-200 text-slate-700",
  pending: "bg-slate-200 text-slate-700",
  running: "bg-sky-100 text-sky-800",
  succeeded: "bg-emerald-100 text-emerald-800",
  failed: "bg-red-100 text-red-800",
  skipped: "bg-slate-100 text-slate-600",
  cancelled: "bg-slate-200 text-slate-600",
  rejected: "bg-red-50 text-red-700",
};

/** "2/3 done · 1 failed": finished devices out of all, then the problems. */
export function progressText(job: Pick<Job, "target_count" | "target_status">): string {
  const s = job.target_status;
  const finished = (s.succeeded ?? 0) + (s.failed ?? 0) + (s.skipped ?? 0) + (s.cancelled ?? 0);
  const parts = [`${finished}/${job.target_count} done`];
  if (s.running) parts.push(`${s.running} running`);
  if (s.failed) parts.push(`${s.failed} failed`);
  if (s.skipped) parts.push(`${s.skipped} skipped`);
  if (s.cancelled) parts.push(`${s.cancelled} cancelled`);
  return parts.join(" · ");
}

/** 1002334208 -> "1.0 GB". Decimal units, as the devices report sizes. */
export function formatBytes(bytes: number | null): string {
  if (bytes == null) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(1)} ${units[unit]}`;
}

/** Value of an <input type="datetime-local"> (local time) -> ISO 8601 with zone, or null. */
export function localInputToIso(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

/** Which upgrade step names mean in plain words. */
export const STEP_LABELS: Record<string, string> = {
  "pre-checks": "pre-checks",
  copy: "copying the image",
  verify: "verifying the MD5",
  boot: "setting the boot image",
  reload: "reloading",
  waiting: "waiting for the device",
  "post-checks": "post-checks",
};

/** ONTAP updates (through the API) use the same step names with other meanings. */
export const ONTAP_STEP_LABELS: Record<string, string> = {
  "pre-checks": "pre-checks",
  copy: "downloading the package",
  verify: "running ONTAP's update checks",
  upgrade: "updating the nodes",
  "post-checks": "post-checks",
};

export const NIMBLE_STEP_LABELS: Record<string, string> = {
  "pre-checks": "pre-checks",
  copy: "downloading the package from HPE",
  verify: "running NimbleOS's update checks",
  upgrade: "updating the controllers",
  "post-checks": "post-checks",
};

/** Arrays updated through their API rather than over SSH. */
export const API_UPGRADE_PLATFORMS: readonly string[] = ["netapp_ontap", "hpe_nimble"];

export function upgradeStepLabels(platform: string | null | undefined): Record<string, string> {
  if (platform === "netapp_ontap") return ONTAP_STEP_LABELS;
  if (platform === "hpe_nimble") return NIMBLE_STEP_LABELS;
  return STEP_LABELS;
}
