import type { StorageParams } from "../types/api";

const GIB = 1024 ** 3;

/** Binary units, as the arrays report capacity: 536870912000 -> "500 GiB", 13194139533312 -> "12.0 TiB". */
export function formatCapacity(bytes: number | null | undefined): string {
  if (bytes == null) return "—";
  const gib = bytes / GIB;
  if (gib >= 1024) return `${(gib / 1024).toFixed(1)} TiB`;
  if (gib >= 10) return `${Math.round(gib)} GiB`;
  if (gib >= 0.1) return `${gib.toFixed(1)} GiB`;
  return `${Math.round(bytes / 1024 ** 2)} MiB`;
}

export function usagePercent(used: number | null | undefined, size: number | null | undefined): number | null {
  if (used == null || !size) return null;
  return Math.round((used / size) * 1000) / 10;
}

/** Bar colour: red at or past the provisioning limit, amber within 10 points of it. */
export function usageColor(percent: number | null, limit: number): string {
  if (percent == null) return "bg-slate-300";
  if (percent >= limit) return "bg-red-500";
  if (percent >= limit - 10) return "bg-amber-500";
  return "bg-emerald-500";
}

/** Same rule as the backend: start with a letter or _, then letters, digits and _. */
export function volumeNameError(name: string): string | null {
  if (!name) return "required";
  if (name.length > 200) return "at most 200 characters";
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) return "letters, digits and _ only, not starting with a digit";
  return null;
}

/** "10.0.0.0/24, 10.0.1.5\n10.0.2.0/24" -> ["10.0.0.0/24", "10.0.1.5", "10.0.2.0/24"] */
export function splitList(text: string): string[] {
  return text
    .split(/[\s,;]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

const OPERATION_LABELS: Record<StorageParams["operation"], string> = {
  "create-volume": "Create volume",
  "resize-volume": "Resize volume",
  "delete-volume": "Delete volume",
};

/** One line describing what a storage job changes. */
export function storageJobSummary(p: StorageParams): string {
  const parts = [`${OPERATION_LABELS[p.operation] ?? p.operation} ${p.svm}/${p.name}`];
  if (p.operation !== "delete-volume" && p.size_bytes) parts.push(formatCapacity(p.size_bytes));
  if (p.operation === "create-volume") {
    if (p.pool) parts.push(p.pool);
    if (p.protocol === "nfs") parts.push(`NFS for ${p.nfs_clients.join(", ")}`);
    if (p.protocol === "iscsi")
      parts.push(`iSCSI LUN ${formatCapacity(p.lun_size_bytes)} for ${p.initiators.join(", ")}`);
  }
  return parts.join(" · ");
}

/** Storage step names in plain words. */
export const STORAGE_STEP_LABELS: Record<string, string> = {
  "export policy": "creating the export policy",
  "create volume": "creating the volume",
  "create LUN": "creating the LUN",
  "map LUN": "mapping the LUN",
  "resize volume": "resizing",
  "delete LUNs": "deleting the LUNs",
  "delete volume": "deleting the volume",
  "clean up": "cleaning up",
};

export const STORAGE_PLATFORMS = ["netapp_ontap", "hpe_nimble", "hpe_alletra"] as const;

/** Volume / LUN provisioning through DCM jobs: ONTAP only for now. */
export const PROVISIONING_PLATFORMS: readonly string[] = ["netapp_ontap"];

export interface StorageTerms {
  pools: string;
  pool: string;
  svms: string;
  svm: string;
  igroups: string;
}

const ONTAP: StorageTerms = { pools: "Aggregates", pool: "Aggregate", svms: "SVMs", svm: "SVM", igroups: "igroups" };

export const STORAGE_TERMS: Record<string, StorageTerms> = {
  netapp_ontap: ONTAP,
  hpe_nimble: { pools: "Pools", pool: "Pool", svms: "Group", svm: "Group", igroups: "Initiator groups" },
  hpe_alletra: { pools: "CPGs", pool: "CPG", svms: "System", svm: "System", igroups: "Hosts (VLUNs)" },
};

export function storagePlatform(platform: string | null | undefined): string {
  return platform ?? "netapp_ontap";
}

export function storageTerms(platform: string | null | undefined): StorageTerms {
  return STORAGE_TERMS[storagePlatform(platform)] ?? ONTAP;
}

export function canProvision(platform: string | null | undefined): boolean {
  return PROVISIONING_PLATFORMS.includes(storagePlatform(platform));
}
