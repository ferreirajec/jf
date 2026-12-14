import type {
  ComputeConnection,
  ConnectionStatus,
  HciArea,
  HciDisk,
  HciFinding,
  HciHost,
  HciSeverity,
  HostNic,
  PowerState,
} from "../types/api";

/** The virtualisation platforms a device can be discovered through. */
export const COMPUTE_PLATFORMS = ["vmware_vcenter", "microsoft_hyperv", "hpe_morpheus", "hpe_simplivity"] as const;

export const PLATFORM_LABEL: Record<string, string> = {
  vmware_vcenter: "VMware vCenter / ESXi",
  microsoft_hyperv: "Microsoft Hyper-V (WinRM)",
  hpe_morpheus: "HPE Morpheus VM Essentials",
  hpe_simplivity: "HPE SimpliVity (OVC)",
  netapp_ontap: "NetApp ONTAP",
  hpe_nimble: "HPE Alletra 5000/6000, Nimble (NimbleOS API)",
  hpe_alletra: "HPE Alletra MP, 9000, Primera, 3PAR (WSAPI)",
};

/** The API port each platform listens on by default (Hyper-V: WinRM over HTTPS). */
export const DEFAULT_API_PORT: Record<string, number> = {
  vmware_vcenter: 443,
  microsoft_hyperv: 5986,
  hpe_morpheus: 443,
  hpe_simplivity: 443,
  netapp_ontap: 443,
  hpe_nimble: 5392,
  hpe_alletra: 443, // 3PAR: 8080
};

export function isComputePlatform(platform: string | null | undefined): boolean {
  return !!platform && (COMPUTE_PLATFORMS as readonly string[]).includes(platform);
}

export const POWER_STYLE: Record<PowerState, string> = {
  on: "bg-emerald-100 text-emerald-800",
  off: "bg-slate-200 text-slate-700",
  suspended: "bg-amber-100 text-amber-800",
  unknown: "bg-slate-100 text-slate-500",
};

export const STATUS_STYLE: Record<ConnectionStatus, string> = {
  matched: "bg-emerald-100 text-emerald-800",
  unmatched: "bg-slate-100 text-slate-600",
  ambiguous: "bg-amber-100 text-amber-800",
  down: "bg-red-100 text-red-700",
};

/** 25000 -> "25G", 1000 -> "1G", 100 -> "100M". */
export function formatSpeed(mbps: number | null | undefined): string {
  if (mbps == null) return "—";
  if (mbps >= 1000) return `${Number.isInteger(mbps / 1000) ? mbps / 1000 : (mbps / 1000).toFixed(1)}G`;
  return `${mbps}M`;
}

/** 2294 MHz -> "2.29 GHz"; a cluster total of 96000 -> "96.0 GHz". */
export function formatMhz(mhz: number | null | undefined): string {
  if (mhz == null) return "—";
  return mhz >= 1000 ? `${(mhz / 1000).toFixed(mhz >= 10000 ? 1 : 2)} GHz` : `${mhz} MHz`;
}

/** How a connection was found, in words. */
const VIA_LABEL: Record<string, string> = {
  "hypervisor-cdp": "CDP (host)",
  "hypervisor-lldp": "LLDP (host)",
  "switch-cdp": "CDP (switch)",
  "switch-lldp": "LLDP (switch)",
  "fc-login": "FC login",
  "nfs-export": "NFS export",
  "lun-id": "LUN id",
  "mac-table": "MAC table (switch)",
};

export function viaLabel(via: string[]): string {
  return via.map((v) => VIA_LABEL[v] ?? v).join(" + ");
}

/** Seen from both ends (the host and the switch agree). */
export function confirmed(c: ComputeConnection): boolean {
  return c.via.some((v) => v.startsWith("hypervisor-")) && c.via.some((v) => v.startsWith("switch-"));
}

/** What the host says is at the other end of a NIC: "leaf-01 Ethernet1/5". */
export function peerLabel(nic: HostNic): string {
  if (!nic.peer) return "";
  return [nic.peer.system ?? nic.peer.address ?? nic.peer.chassis_id, nic.peer.port].filter(Boolean).join(" ");
}

export interface ConnectionCounts {
  total: number;
  matched: number;
  problems: number; // down, ambiguous
  vlanIssues: number; // the switch port does not carry the host's VLANs
}

export function countConnections(rows: ComputeConnection[]): ConnectionCounts {
  return {
    total: rows.length,
    matched: rows.filter((c) => c.status === "matched").length,
    problems: rows.filter((c) => c.status === "down" || c.status === "ambiguous").length,
    vlanIssues: rows.filter((c) => (c.issues?.length ?? 0) > 0).length,
  };
}

/** Filter for the connections table: matches host, ports, MAC/WWPN and the far end. */
export function connectionMatches(c: ComputeConnection, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [c.source, c.source_port, c.source_detail, c.target_name, c.target_port, c.target_detail]
    .filter(Boolean)
    .some((v) => (v as string).toLowerCase().includes(q));
}

/** "Prod/SQL" folders and the datacenter, for a VM's location line. */
export function location(parts: (string | null | undefined)[]): string {
  return parts.filter(Boolean).join(" / ") || "—";
}

// --- HCI (HPE SimpliVity) ----------------------------------------------------------------

export const HCI_AREAS: [HciArea, string][] = [
  ["version", "Versions"],
  ["arbiter", "Arbiter"],
  ["controller", "Virtual controllers"],
  ["federation", "Federation"],
  ["storage", "Storage"],
  ["hardware", "Hardware"],
];

export const CHECK_STYLE: Record<HciSeverity, string> = {
  error: "bg-red-100 text-red-800",
  warning: "bg-amber-100 text-amber-800",
  ok: "bg-emerald-100 text-emerald-800",
};

const RANK: Record<HciSeverity, number> = { ok: 0, warning: 1, error: 2 };

/** The worst result of each area, for the federation's check list; null: nothing checked. */
export function areaStatus(checks: HciFinding[]): Record<HciArea, HciSeverity | null> {
  const out = Object.fromEntries(HCI_AREAS.map(([a]) => [a, null])) as Record<HciArea, HciSeverity | null>;
  for (const f of checks) {
    const now = out[f.area];
    if (now == null || RANK[f.severity] > RANK[now]) out[f.area] = f.severity;
  }
  return out;
}

/** "ALIVE" is the only healthy state of an OmniStack Virtual Controller. */
export function ovcHealthy(host: Pick<HciHost, "state">): boolean {
  return (host.state ?? "").toUpperCase() === "ALIVE";
}

/** The disks that need attention: not healthy, or worn down to 10 % of their life. */
export function badDisks(disks: HciDisk[]): HciDisk[] {
  const good = new Set(["green", "healthy", "ok", "online", "normal", "good", "present", "optimal", "ready"]);
  const fine = (v: string | null) => !v || good.has(v.toLowerCase());
  return disks.filter(
    (d) => !fine(d.status) || !fine(d.health) || (d.life_remaining != null && d.life_remaining <= 10),
  );
}

/** "4 of 5" while an upgrade is not committed; null when the levels match or are unknown. */
export function featureLevel(host: Pick<HciHost, "current_feature_level" | "potential_feature_level">): string | null {
  const { current_feature_level: cur, potential_feature_level: pot } = host;
  if (cur == null || pot == null || cur >= pot) return null;
  return `${cur} of ${pot}`;
}
