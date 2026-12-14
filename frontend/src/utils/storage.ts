import type { ReadinessBrief, ReadinessReport, StorageParams, StorageProtocol } from "../types/api";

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

/** Same rules as the backend drivers. ONTAP: a letter or _, then letters, digits and _. */
export function volumeNameError(name: string, platform?: string | null): string | null {
  if (!name) return "required";
  const rules = storageRules(platform);
  if (name.length > rules.maxName) return `at most ${rules.maxName} characters`;
  if (!rules.namePattern.test(name)) return rules.nameHint;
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
    if (p.protocol === "iscsi" && p.lun_size_bytes)
      parts.push(`iSCSI LUN ${formatCapacity(p.lun_size_bytes)} for ${p.initiators.join(", ")}`);
    else if (p.protocol === "iscsi") parts.push(`iSCSI for ${p.initiators.join(", ")}`);
    if (p.protocol === "fc") parts.push(`FC for ${p.initiators.join(", ")}`);
  }
  return parts.join(" · ");
}

/** Storage step names in plain words. */
export const STORAGE_STEP_LABELS: Record<string, string> = {
  "export policy": "creating the export policy",
  "create volume": "creating the volume",
  "create LUN": "creating the LUN",
  "map LUN": "mapping the LUN",
  "map volume": "giving the hosts access",
  "create host": "creating the host",
  "export volume": "exporting the volume",
  "unmap volume": "removing the hosts' access",
  "unexport volume": "unexporting the volume",
  "resize volume": "resizing",
  "delete LUNs": "deleting the LUNs",
  "delete volume": "deleting the volume",
  "clean up": "cleaning up",
};

export const STORAGE_PLATFORMS = ["netapp_ontap", "hpe_nimble", "hpe_alletra"] as const;

/** Volume / LUN provisioning through DCM jobs. */
export const PROVISIONING_PLATFORMS: readonly string[] = ["netapp_ontap", "hpe_nimble", "hpe_alletra"];

/** What a provisioning request may ask of each platform (the backend checks the same). */
export interface StorageRules {
  protocols: StorageProtocol[];
  namePattern: RegExp;
  maxName: number;
  nameHint: string;
  canShrink: boolean;
  /** ONTAP: a LUN inside the volume, with its own size and OS type. HPE: the volume is the LUN. */
  separateLun: boolean;
  /** Thin volumes take space only as data is written. */
  thin: boolean;
  /** The pools draw on the system's free space: the usage limit applies to the whole system. */
  sharedFreeSpace: boolean;
  /** What happens to the hosts' access objects. */
  accessHint: string;
}

const ONTAP_RULES: StorageRules = {
  protocols: ["nfs", "iscsi", "none"],
  namePattern: /^[A-Za-z_][A-Za-z0-9_]*$/,
  maxName: 200,
  nameHint: "letters, digits and _ only, not starting with a digit",
  canShrink: true,
  separateLun: true,
  thin: false,
  sharedFreeSpace: false,
  accessHint: "The hosts that see the LUN; an igroup is created for them",
};

export const STORAGE_RULES: Record<string, StorageRules> = {
  netapp_ontap: ONTAP_RULES,
  hpe_nimble: {
    protocols: ["iscsi", "fc", "none"],
    namePattern: /^[A-Za-z0-9][A-Za-z0-9.:-]*$/,
    maxName: 215,
    nameHint: "letters, digits, '-', '.' and ':' (not first)",
    canShrink: false,
    separateLun: false,
    thin: true,
    sharedFreeSpace: false,
    accessHint: "The hosts that see the volume; an initiator group <volume>-ig is created for them",
  },
  hpe_alletra: {
    protocols: ["iscsi", "fc", "none"],
    namePattern: /^[A-Za-z0-9_.-]+$/,
    maxName: 31,
    nameHint: "letters, digits, '.', '-' and '_'",
    canShrink: false,
    separateLun: false,
    thin: true,
    sharedFreeSpace: true,
    accessHint:
      "The hosts that see the volume: exported to the hosts the array knows them by; the others go in a new host dcm-<volume>",
  },
};

export function storageRules(platform: string | null | undefined): StorageRules {
  return STORAGE_RULES[storagePlatform(platform)] ?? ONTAP_RULES;
}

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

/** A short badge for the latest upgrade readiness check of an array (stored, manual or scheduled). */
export function readinessBadge(r: ReadinessBrief | null | undefined): { label: string; style: string; title: string } {
  if (!r) return { label: "Not checked", style: "bg-slate-100 text-slate-600", title: "Upgrade readiness has not been checked yet" };
  const when = `${r.trigger === "scheduled" ? "Scheduled" : "Manual"} check, ${new Date(r.checked_at).toLocaleString()}`;
  if (r.failure) return { label: "Check failed", style: "bg-slate-200 text-slate-700", title: `${when}: ${r.failure}` };
  if (!r.ready || r.errors > 0)
    return {
      label: `Not ready · ${r.errors} error${r.errors === 1 ? "" : "s"}`,
      style: "bg-red-100 text-red-800",
      title: `${when}: ${r.summary}`,
    };
  if (r.warnings > 0)
    return {
      label: `Ready · ${r.warnings} warning${r.warnings === 1 ? "" : "s"}`,
      style: "bg-amber-100 text-amber-800",
      title: `${when}: ${r.summary}`,
    };
  return { label: "Ready", style: "bg-emerald-100 text-emerald-800", title: `${when}: ${r.summary}` };
}

/** The brief of a stored result, as the history lists it. */
export function readinessBrief(r: ReadinessReport): ReadinessBrief {
  return {
    checked_at: r.checked_at,
    trigger: r.trigger ?? "manual",
    ready: r.ready,
    errors: r.errors ?? 0,
    warnings: r.warnings ?? 0,
    summary: r.summary,
    failure: r.failure ?? null,
  };
}

export interface ReadinessHistoryRow {
  checkedAt: string;
  trigger: string;
  badge: { label: string; style: string; title: string };
  detail: string;
  /** The result differs from the one before it (older): the array's state changed. */
  changed: boolean;
}

/** The kept results of an array, newest first, marking those where the outcome changed. */
export function readinessHistory(reports: ReadinessReport[]): ReadinessHistoryRow[] {
  return reports.map((r, i) => {
    const brief = readinessBrief(r);
    const badge = readinessBadge(brief);
    const older = reports[i + 1];
    return {
      checkedAt: r.checked_at,
      trigger: brief.trigger === "scheduled" ? "scheduled" : "manual",
      badge,
      detail: brief.failure ?? brief.summary,
      changed: older !== undefined && readinessBadge(readinessBrief(older)).label !== badge.label,
    };
  });
}
