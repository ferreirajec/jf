import { describe, expect, it } from "vitest";
import { credentialSummary } from "./format";
import { vaultKeys, vaultLocation } from "./vault";

describe("vault helpers", () => {
  it("lists the keys of each kind", () => {
    expect(vaultKeys("snmp-v2c")).toEqual(["community"]);
    expect(vaultKeys("api")).toEqual(["username", "password"]);
    expect(vaultKeys("ssh")).toContain("private_key");
    expect(vaultKeys("snmp-v3", "authPriv")).toEqual(["username", "auth_password", "priv_password"]);
    expect(vaultKeys("snmp-v3", "noAuthNoPriv")).toEqual(["username"]);
  });

  it("shows where the secret is", () => {
    expect(vaultLocation({ vault_mount: null, vault_path: "dcm/ios" }, "secret")).toBe("secret/dcm/ios");
    expect(vaultLocation({ vault_mount: "network", vault_path: "a" }, "secret")).toBe("network/a");
    expect(vaultLocation({ vault_mount: null, vault_path: null }, "secret")).toBe("");
  });

  it("summarises Vault credentials", () => {
    const c = { kind: "ssh", username: null, auth_protocol: null, priv_protocol: null, secret_source: "vault" as const };
    expect(credentialSummary(c)).toBe("SSH · Vault");
    expect(credentialSummary({ ...c, kind: "api", username: "admin" })).toBe("API admin · Vault");
  });
});
