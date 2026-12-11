export function formatUptime(seconds: number | null): string {
  if (seconds == null) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

export function formatDate(value: string | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleString();
}

export function credentialSummary(c: {
  kind: string;
  username: string | null;
  auth_protocol: string | null;
  priv_protocol: string | null;
  secret_fields?: string[];
}): string {
  if (c.kind === "snmp-v2c") return "SNMP v2c";
  if (c.kind === "ssh") {
    const f = c.secret_fields ?? [];
    const methods = [f.includes("private_key") && "key", f.includes("password") && "password"].filter(Boolean);
    return [`SSH ${c.username ?? ""}`, methods.join(" + "), f.includes("enable_secret") && "enable"]
      .filter(Boolean)
      .join(" · ");
  }
  const level = c.priv_protocol ? "authPriv" : c.auth_protocol ? "authNoPriv" : "noAuthNoPriv";
  const protos = [c.auth_protocol, c.priv_protocol].filter(Boolean).join("/");
  return `SNMP v3 ${c.username ?? ""} · ${level}${protos ? ` (${protos})` : ""}`;
}
