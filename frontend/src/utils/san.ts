import type { SanLoginKind, SanPort } from "../types/api";

/** A port with errors worth a look: CRC, link failures or loss of sync. */
export function portErrors(p: SanPort): number {
  return (p.crc_errors ?? 0) + (p.link_failures ?? 0) + (p.sync_losses ?? 0);
}

export function formatCount(n: number | null): string {
  if (n == null) return "—";
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(1)}g`;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}m`;
  if (n >= 10_000) return `${Math.round(n / 1000)}k`;
  return String(n);
}

export const KIND_STYLE: Record<SanLoginKind, string> = {
  initiator: "bg-sky-100 text-sky-800",
  target: "bg-violet-100 text-violet-800",
  "initiator+target": "bg-indigo-100 text-indigo-800",
  unknown: "bg-slate-100 text-slate-600",
};

/** "F" -> "F-port (device)", "E"/"TE" -> ISL. */
export function portRole(type: string | null): string {
  if (!type) return "";
  if (type === "F" || type === "FL" || type === "N") return "device";
  if (type === "E" || type === "TE" || type === "EX" || type === "VE") return "ISL";
  return "";
}

/** Matches a WWPN typed with or without colons, in any case. */
export function wwnMatches(wwn: string, query: string): boolean {
  const plain = (s: string) => s.toLowerCase().replace(/[^0-9a-f]/g, "");
  const q = plain(query);
  return q.length > 0 && plain(wwn).includes(q);
}
