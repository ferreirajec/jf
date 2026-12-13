import type { CredentialKind } from "../types/api";

/** The keys DCM reads from the Vault secret of a credential of this kind. */
export function vaultKeys(kind: CredentialKind, snmpLevel?: "noAuthNoPriv" | "authNoPriv" | "authPriv"): string[] {
  switch (kind) {
    case "snmp-v2c":
      return ["community"];
    case "api":
      return ["username", "password"];
    case "ssh":
      return ["username", "password", "private_key", "passphrase", "enable_secret"];
    default:
      return [
        "username",
        ...(snmpLevel === "noAuthNoPriv" ? [] : ["auth_password"]),
        ...(snmpLevel === "authPriv" ? ["priv_password"] : []),
      ];
  }
}

export function vaultLocation(c: { vault_mount: string | null; vault_path: string | null }, defaultMount: string): string {
  return c.vault_path ? `${c.vault_mount ?? defaultMount}/${c.vault_path}` : "";
}
