import type { JobStatus, TargetStatus } from "../types/api";
import { STATUS_STYLES, jobStatusLabel } from "../utils/jobs";

export function JobStatusBadge({ status }: { status: JobStatus | TargetStatus }) {
  const label = status in jobStatusLabel ? jobStatusLabel[status as JobStatus] : status;
  return (
    <span className={`inline-block whitespace-nowrap rounded px-2 py-0.5 text-xs font-medium ${STATUS_STYLES[status]}`}>
      {label}
    </span>
  );
}
