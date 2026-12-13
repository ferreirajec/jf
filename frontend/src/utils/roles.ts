import type { Role } from "../types/api";

/** Mirrors the backend rules; the API enforces them, this only hides buttons. */
export const canManageFirmware = (role?: Role) =>
  role === "admin" || role === "network-engineer" || role === "storage-engineer";
export const canRequestJobs = (role?: Role) => !!role && role !== "viewer" && role !== "auditor";
export const canEditDevices = (role?: Role) =>
  role === "admin" || role === "operator" || role === "network-engineer" || role === "storage-engineer";
export const canReadAudit = (role?: Role) => role === "admin" || role === "auditor";
