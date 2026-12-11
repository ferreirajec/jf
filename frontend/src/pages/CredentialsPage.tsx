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

type Level = "noAuthNoPriv" | "authNoPriv" | "authPriv";

interface FormState {
  name: string;
  kind: CredentialKind;
  description: string;
  community: string;
  snmp_username: string;
  level: Level;
  auth_protocol: AuthProtocol;
  auth_password: string;
  priv_protocol: PrivProtocol;
  priv_password: string;
  context_name: string;
}

const EMPTY: FormState = {
  name: "",
  kind: "snmp-v3",
  description: "",
  community: "",
  snmp_username: "",
  level: "authPriv",
  auth_protocol: "SHA256",
  auth_password: "",
  priv_protocol: "AES",
  priv_password: "",
  context_name: "",
};

function toRequest(f: FormState): CredentialCreate {
  const base = { name: f.name, kind: f.kind, description: f.description || undefined };
  if (f.kind === "snmp-v2c") return { ...base, community: f.community };
  const auth = f.level !== "noAuthNoPriv";
  const priv = f.level === "authPriv";
  return {
    ...base,
    snmp_username: f.snmp_username,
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
  const input = (key: keyof FormState, type = "text", required = true) => (
    <input
      type={type}
      className={inputClass}
      value={form[key] as string}
      onChange={(e) => set(key, e.target.value as never)}
      required={required}
      minLength={type === "password" ? 8 : undefined}
      autoComplete={type === "password" ? "new-password" : "off"}
    />
  );

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    create.mutate(form);
  }

  const v3 = form.kind === "snmp-v3";

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold">Credentials</h1>
          <p className="text-sm text-slate-500">
            SNMP access used for discovery. Community strings and passwords are stored encrypted and never shown again.
          </p>
        </div>
        <button
          onClick={() => setShowForm((v) => !v)}
          className="rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700"
        >
          {showForm ? "Cancel" : "Add credential"}
        </button>
      </div>

      {showForm && (
        <form onSubmit={onSubmit} className="space-y-4 rounded-lg bg-white p-4 shadow">
          <div className="grid grid-cols-3 gap-3">
            <Field label="Name">{input("name")}</Field>
            <Field label="SNMP version">
              <select className={inputClass} value={form.kind} onChange={(e) => set("kind", e.target.value as CredentialKind)}>
                <option value="snmp-v3">SNMP v3</option>
                <option value="snmp-v2c">SNMP v2c</option>
              </select>
            </Field>
            <Field label="Description">{input("description", "text", false)}</Field>
          </div>

          {!v3 && (
            <div className="grid grid-cols-3 gap-3">
              <Field label="Community">{input("community", "password")}</Field>
            </div>
          )}

          {v3 && (
            <>
              <div className="grid grid-cols-3 gap-3">
                <Field label="Username">{input("snmp_username")}</Field>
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
                  <Field label="Auth password" hint="At least 8 characters">
                    {input("auth_password", "password")}
                  </Field>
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
                  <Field label="Privacy password" hint="At least 8 characters">
                    {input("priv_password", "password")}
                  </Field>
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
            {["Name", "Type", "Description", "Devices", ""].map((h) => (
              <th key={h} className="px-3 py-2 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {credentials.data?.length === 0 && (
            <tr><td colSpan={5} className="px-3 py-6 text-center text-slate-500">No credentials yet.</td></tr>
          )}
          {credentials.data?.map((c) => (
            <tr key={c.id} className="border-t">
              <td className="px-3 py-2 font-medium">{c.name}</td>
              <td className="px-3 py-2">{credentialSummary(c)}</td>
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
