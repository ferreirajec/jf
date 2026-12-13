import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { Field, inputClass } from "../components/Field";
import { api } from "../services/api";
import {
  AUTH_PROTOCOLS,
  PRIV_PROTOCOLS,
  type AuthProtocol,
  type CredentialCreate,
  type CredentialKind,
  type PrivProtocol,
} from "../types/api";
import { credentialSummary } from "../utils/format";
import { vaultKeys, vaultLocation } from "../utils/vault";

type Level = "noAuthNoPriv" | "authNoPriv" | "authPriv";

interface FormState {
  name: string;
  kind: CredentialKind;
  description: string;
  community: string;
  username: string;
  level: Level;
  auth_protocol: AuthProtocol;
  auth_password: string;
  priv_protocol: PrivProtocol;
  priv_password: string;
  context_name: string;
  password: string;
  private_key: string;
  passphrase: string;
  enable_secret: string;
  source: "database" | "vault";
  vault_path: string;
  vault_mount: string;
}

const EMPTY: FormState = {
  name: "",
  kind: "snmp-v3",
  description: "",
  community: "",
  username: "",
  level: "authPriv",
  auth_protocol: "SHA256",
  auth_password: "",
  priv_protocol: "AES",
  priv_password: "",
  context_name: "",
  password: "",
  private_key: "",
  passphrase: "",
  enable_secret: "",
  source: "database",
  vault_path: "",
  vault_mount: "",
};

function toRequest(f: FormState): CredentialCreate {
  const base = { name: f.name, kind: f.kind, description: f.description || undefined };
  if (f.source === "vault") {
    const auth = f.kind === "snmp-v3" && f.level !== "noAuthNoPriv";
    const priv = f.kind === "snmp-v3" && f.level === "authPriv";
    return {
      ...base,
      vault_path: f.vault_path.trim(),
      vault_mount: f.vault_mount.trim() || undefined,
      username: f.kind !== "snmp-v2c" && f.username ? f.username : undefined,
      ...(f.kind === "snmp-v3"
        ? {
            auth_protocol: auth ? f.auth_protocol : null,
            priv_protocol: priv ? f.priv_protocol : null,
            context_name: f.context_name || undefined,
          }
        : {}),
    };
  }
  if (f.kind === "snmp-v2c") return { ...base, community: f.community };
  if (f.kind === "api") return { ...base, username: f.username, password: f.password };
  if (f.kind === "ssh")
    return {
      ...base,
      username: f.username,
      password: f.password || undefined,
      private_key: f.private_key.trim() ? f.private_key : undefined,
      passphrase: f.passphrase || undefined,
      enable_secret: f.enable_secret || undefined,
    };
  const auth = f.level !== "noAuthNoPriv";
  const priv = f.level === "authPriv";
  return {
    ...base,
    username: f.username,
    auth_protocol: auth ? f.auth_protocol : null,
    auth_password: auth ? f.auth_password : undefined,
    priv_protocol: priv ? f.priv_protocol : null,
    priv_password: priv ? f.priv_password : undefined,
    context_name: f.context_name || undefined,
  };
}

export function CredentialsPage() {
  const qc = useQueryClient();
  const [form, setForm] = useState<FormState>(EMPTY);
  const [showForm, setShowForm] = useState(false);
  const credentials = useQuery({ queryKey: ["credentials"], queryFn: api.listCredentials });
  const vault = useQuery({ queryKey: ["vault-status"], queryFn: api.vaultStatus, staleTime: 60_000 });
  const [checks, setChecks] = useState<Record<number, string>>({});
  const check = useMutation({
    mutationFn: api.vaultCheck,
    onSuccess: (r, id) =>
      setChecks((c) => ({ ...c, [id]: r.ok ? `OK: ${r.fields.join(", ")}` : `Problem: ${r.error}` })),
    onError: (e: Error, id) => setChecks((c) => ({ ...c, [id]: `Problem: ${e.message}` })),
  });
  const v = vault.data;

  const create = useMutation({
    mutationFn: (f: FormState) => api.createCredential(toRequest(f)),
    onSuccess: () => {
      setForm(EMPTY);
      setShowForm(false);
      qc.invalidateQueries({ queryKey: ["credentials"] });
    },
  });
  const remove = useMutation({
    mutationFn: api.deleteCredential,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["credentials"] }),
  });

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm({ ...form, [key]: value });
  const input = (key: keyof FormState, type = "text", required = true, minLength?: number) => (
    <input
      type={type}
      className={inputClass}
      value={form[key] as string}
      onChange={(e) => set(key, e.target.value as never)}
      required={required}
      minLength={minLength}
      autoComplete={type === "password" ? "new-password" : "off"}
    />
  );

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    create.mutate(form);
  }

  const inVault = form.source === "vault";
  const v3 = form.kind === "snmp-v3";
  const ssh = form.kind === "ssh" && !inVault;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold">Credentials</h1>
          <p className="text-sm text-slate-500">
            SNMP, SSH and API (storage array, vCenter) access used for discovery and jobs. Community strings, passwords and keys are stored encrypted and never
            shown again — or kept in HashiCorp Vault and read when they are used.
          </p>
          {v?.configured && (
            <p className="mt-1 text-sm" data-testid="vault-status">
              <span className="text-slate-500">Vault {v.address}: </span>
              {v.reachable && v.authenticated && !v.sealed ? (
                <span className="text-green-700">
                  connected (v{v.version}, {v.auth_method}
                  {v.namespace ? `, namespace ${v.namespace}` : ""}, KV v{v.kv_version} at {v.kv_mount}/)
                </span>
              ) : (
                <span className="text-red-700">{v.error ?? "not reachable"}</span>
              )}
            </p>
          )}
        </div>
        <button
          onClick={() => setShowForm((v) => !v)}
          className="shrink-0 whitespace-nowrap rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700"
        >
          {showForm ? "Cancel" : "Add credential"}
        </button>
      </div>

      {showForm && (
        <form onSubmit={onSubmit} className="space-y-4 rounded-lg bg-white p-4 shadow">
          <div className="grid grid-cols-3 gap-3">
            <Field label="Name">{input("name")}</Field>
            <Field label="Type">
              <select className={inputClass} value={form.kind} onChange={(e) => set("kind", e.target.value as CredentialKind)}>
                <option value="snmp-v3">SNMP v3</option>
                <option value="snmp-v2c">SNMP v2c</option>
                <option value="ssh">SSH (CLI)</option>
                <option value="api">API (storage arrays, vCenter)</option>
              </select>
            </Field>
            <Field label="Description">{input("description", "text", false)}</Field>
          </div>

          <fieldset className="flex flex-wrap items-center gap-4 text-sm">
            <legend className="sr-only">Where the secrets are kept</legend>
            <span className="text-slate-500">Secrets:</span>
            <label className="flex items-center gap-1">
              <input type="radio" checked={!inVault} onChange={() => set("source", "database")} />
              stored in DCM (encrypted)
            </label>
            <label className={`flex items-center gap-1 ${v?.configured ? "" : "text-slate-400"}`}>
              <input
                type="radio"
                checked={inVault}
                disabled={!v?.configured}
                onChange={() => set("source", "vault")}
              />
              in HashiCorp Vault{v?.configured ? "" : " (not configured: set VAULT_ADDR)"}
            </label>
          </fieldset>

          {inVault && (
            <div className="grid grid-cols-3 gap-3">
              <Field label="Vault path" hint={`In the KV engine, e.g. dcm/network/core-switches`}>
                {input("vault_path")}
              </Field>
              <Field label="Mount" hint={`Empty: ${v?.kv_mount ?? "secret"}`}>
                {input("vault_mount", "text", false)}
              </Field>
              {form.kind !== "snmp-v2c" && (
                <Field label="Username" hint="Optional: the secret's username key wins">
                  {input("username", "text", false)}
                </Field>
              )}
              <p className="col-span-3 text-xs text-slate-500">
                Keys read from the secret: {vaultKeys(form.kind, form.level).map((k) => <code key={k} className="mr-1">{k}</code>)}
                {form.kind === "ssh" && "(password or private_key; the others optional)"}. The secret is checked when you save.
              </p>
            </div>
          )}

          {ssh && (
            <>
              <div className="grid grid-cols-3 gap-3">
                <Field label="Username">{input("username")}</Field>
                <Field label="Password" hint="Optional when a private key is given">
                  {input("password", "password", !form.private_key.trim())}
                </Field>
                <Field label="Enable secret" hint="Only for devices that log in at '>' (Cisco IOS)">
                  {input("enable_secret", "password", false)}
                </Field>
              </div>
              <div className="grid grid-cols-3 gap-3">
                <div className="col-span-2">
                  <Field label="Private key" hint="OpenSSH or PEM (Ed25519, ECDSA or RSA). Optional.">
                    <textarea
                      className={`${inputClass} h-24 font-mono text-xs`}
                      value={form.private_key}
                      onChange={(e) => set("private_key", e.target.value)}
                      placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
                      spellCheck={false}
                    />
                  </Field>
                </div>
                <Field label="Key passphrase" hint="If the key is encrypted">
                  {input("passphrase", "password", false)}
                </Field>
              </div>
            </>
          )}

          {form.kind === "api" && !inVault && (
            <div className="grid grid-cols-3 gap-3">
              <Field label="Username" hint="A REST API user on the array, e.g. ONTAP role admin or a custom one">
                {input("username")}
              </Field>
              <Field label="Password">{input("password", "password")}</Field>
            </div>
          )}

          {form.kind === "snmp-v2c" && !inVault && (
            <div className="grid grid-cols-3 gap-3">
              <Field label="Community">{input("community", "password", true, 1)}</Field>
            </div>
          )}

          {v3 && (
            <>
              <div className="grid grid-cols-3 gap-3">
                {!inVault && <Field label="Username">{input("username")}</Field>}
                <Field label="Security level">
                  <select className={inputClass} value={form.level} onChange={(e) => set("level", e.target.value as Level)}>
                    <option value="authPriv">authPriv (authentication + encryption)</option>
                    <option value="authNoPriv">authNoPriv (authentication only)</option>
                    <option value="noAuthNoPriv">noAuthNoPriv (no security)</option>
                  </select>
                </Field>
                <Field label="Context name" hint="Usually empty">
                  {input("context_name", "text", false)}
                </Field>
              </div>
              {form.level !== "noAuthNoPriv" && (
                <div className="grid grid-cols-3 gap-3">
                  <Field label="Auth protocol">
                    <select
                      className={inputClass}
                      value={form.auth_protocol}
                      onChange={(e) => set("auth_protocol", e.target.value as AuthProtocol)}
                    >
                      {AUTH_PROTOCOLS.map((p) => (
                        <option key={p}>{p}</option>
                      ))}
                    </select>
                  </Field>
                  {!inVault && (
                    <Field label="Auth password" hint="At least 8 characters">
                      {input("auth_password", "password", true, 8)}
                    </Field>
                  )}
                </div>
              )}
              {form.level === "authPriv" && (
                <div className="grid grid-cols-3 gap-3">
                  <Field label="Privacy protocol">
                    <select
                      className={inputClass}
                      value={form.priv_protocol}
                      onChange={(e) => set("priv_protocol", e.target.value as PrivProtocol)}
                    >
                      {PRIV_PROTOCOLS.map((p) => (
                        <option key={p}>{p}</option>
                      ))}
                    </select>
                  </Field>
                  {!inVault && (
                    <Field label="Privacy password" hint="At least 8 characters">
                      {input("priv_password", "password", true, 8)}
                    </Field>
                  )}
                </div>
              )}
            </>
          )}

          <div className="flex items-center justify-end gap-3">
            {create.error && <p role="alert" className="text-sm text-red-600">{create.error.message}</p>}
            <button
              disabled={create.isPending}
              className="rounded bg-emerald-700 px-3 py-1 text-sm text-white hover:bg-emerald-600 disabled:opacity-50"
            >
              Save
            </button>
          </div>
        </form>
      )}

      {remove.error && <p role="alert" className="text-red-600">{remove.error.message}</p>}

      <table className="w-full overflow-hidden rounded-lg bg-white text-sm shadow">
        <thead className="bg-slate-100 text-left">
          <tr>
            {["Name", "Type", "Secrets", "Description", "Devices", ""].map((h) => (
              <th key={h} className="px-3 py-2 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {credentials.data?.length === 0 && (
            <tr><td colSpan={6} className="px-3 py-6 text-center text-slate-500">No credentials yet.</td></tr>
          )}
          {credentials.data?.map((c) => (
            <tr key={c.id} className="border-t">
              <td className="px-3 py-2 font-medium">{c.name}</td>
              <td className="px-3 py-2">{credentialSummary(c)}</td>
              <td className="px-3 py-2">
                {c.secret_source === "vault" ? (
                  <>
                    <span className="font-mono text-xs">{vaultLocation(c, v?.kv_mount ?? "secret")}</span>
                    <button
                      type="button"
                      onClick={() => check.mutate(c.id)}
                      className="ml-2 rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100"
                    >
                      Check
                    </button>
                    {checks[c.id] && (
                      <div className={`text-xs ${checks[c.id].startsWith("OK") ? "text-green-700" : "text-red-700"}`}>
                        {checks[c.id]}
                      </div>
                    )}
                  </>
                ) : (
                  <span className="text-slate-500">DCM (encrypted)</span>
                )}
              </td>
              <td className="px-3 py-2">{c.description ?? "—"}</td>
              <td className="px-3 py-2">{c.device_count}</td>
              <td className="px-3 py-2 text-right">
                <button
                  onClick={() => confirm(`Delete credential ${c.name}?`) && remove.mutate(c.id)}
                  className="text-red-700 hover:underline"
                >
                  Delete
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
