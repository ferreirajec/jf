import type { Role } from "../types/api";

/** Mirrors the backend rules; the API enforces them, this only hides buttons. */
export const canManageFirmware = (role?: Role) =>
  role === "admin" || role === "network-engineer" || role === "storage-engineer";
export const canRequestJobs = (role?: Role) => !!role && role !== "viewer" && role !== "auditor";
export const canEditDevices = (role?: Role) =>
  role === "admin" || role === "operator" || role === "network-engineer" || role === "storage-engineer";
/** Discovery and connection tests: editors and API accounts. */
export const canDiscover = (role?: Role) => canEditDevices(role) || role === "automation";
export const canReadAudit = (role?: Role) => role === "admin" || role === "auditor";

export const ROLES: { value: Role; label: string; description: string }[] = [
  { value: "admin", label: "Admin", description: "everything, including users and notification channels" },
  { value: "network-engineer", label: "Network engineer", description: "devices, firmware, approves jobs" },
  { value: "storage-engineer", label: "Storage engineer", description: "devices, storage, approves jobs" },
  { value: "operator", label: "Operator", description: "devices and credentials, requests jobs" },
  { value: "automation", label: "Automation", description: "API account: discovery and job requests" },
  { value: "auditor", label: "Auditor", description: "read-only, plus the audit trail" },
  { value: "viewer", label: "Viewer", description: "read-only" },
];

/** A first check before the server's (which also refuses common passwords). */
export function passwordHint(password: string, username: string, minLength = 12): string | null {
  if (!password) return null;
  if (password.length < minLength) return `At least ${minLength} characters (${password.length} so far)`;
  if (username.length >= 3 && password.toLowerCase().includes(username.toLowerCase()))
    return "Must not contain the username";
  if (/^\d+$/.test(password)) return "Must not be only digits";
  return null;
}
