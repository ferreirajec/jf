import type { AuditEvent, AuditOutcome } from "../types/api";

export const OUTCOME_STYLES: Record<AuditOutcome, string> = {
  success: "bg-green-100 text-green-800",
  failure: "bg-red-100 text-red-800",
  denied: "bg-amber-100 text-amber-800",
};

/** "create_device" -> "Create device". */
export function actionLabel(action: string): string {
  const text = action.replace(/_/g, " ").trim();
  return text ? text[0].toUpperCase() + text.slice(1) : action;
}

/** What was changed, for the table: the target's name, else its type and id. */
export function targetLabel(e: Pick<AuditEvent, "target_type" | "target_id" | "target_name">): string {
  if (e.target_name) return e.target_name;
  if (e.target_type && e.target_id) return `${e.target_type} #${e.target_id}`;
  return e.target_type ?? "";
}

/** One line from the request body, for the table (secrets arrive already masked). */
export function detailSummary(detail: Record<string, unknown> | null, max = 120): string {
  if (!detail) return "";
  if (typeof detail.error === "string") return detail.error.slice(0, max);
  const body = detail.request;
  if (!body || typeof body !== "object") return "";
  const text = Object.entries(body as Record<string, unknown>)
    .map(([key, value]) => `${key}=${typeof value === "object" ? JSON.stringify(value) : String(value)}`)
    .join(", ");
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** The value of a datetime-local input as an ISO time the API understands. */
export function localToIso(value: string): string | undefined {
  if (!value) return undefined;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}
