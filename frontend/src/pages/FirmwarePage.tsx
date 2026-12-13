import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { ComplianceBadge, complianceLabel } from "../components/ComplianceBadge";
import { Field, inputClass } from "../components/Field";
import { ImagesSection } from "../components/ImagesSection";
import { api } from "../services/api";
import {
  COMPLIANCE_STATUSES,
  type Baseline,
  type BaselineInput,
  type ComplianceStatus,
  type DeviceType,
} from "../types/api";
import { formatDate } from "../utils/format";
import { canManageFirmware, canRequestJobs } from "../utils/roles";

const DEVICE_TYPES: DeviceType[] = ["switch", "router", "firewall", "san-switch", "storage", "server", "hypervisor", "other"];

interface FormState {
  name: string;
  vendor: string;
  model_pattern: string;
  device_type: DeviceType | "";
  versions: string;
  notes: string;
}

const EMPTY: FormState = { name: "", vendor: "", model_pattern: "", device_type: "", versions: "", notes: "" };

export function parseVersions(text: string): string[] {
  return [...new Set(text.split(/[\n,]/).map((v) => v.trim()).filter(Boolean))];
}

function toInput(f: FormState): BaselineInput {
  return {
    name: f.name.trim(),
    vendor: f.vendor.trim(),
    model_pattern: f.model_pattern.trim() || null,
    device_type: f.device_type || null,
    approved_versions: parseVersions(f.versions),
    notes: f.notes.trim() || null,
  };
}

function fromBaseline(b: Baseline): FormState {
  return {
    name: b.name,
    vendor: b.vendor,
    model_pattern: b.model_pattern ?? "",
    device_type: b.device_type ?? "",
    versions: b.approved_versions.join("\n"),
    notes: b.notes ?? "",
  };
}

const cardStyles: Record<ComplianceStatus, string> = {
  "non-compliant": "border-red-300 text-red-800",
  unknown: "border-amber-300 text-amber-800",
  compliant: "border-emerald-300 text-emerald-800",
  "no-baseline": "border-slate-300 text-slate-700",
};

export function FirmwarePage() {
  const qc = useQueryClient();
  const [filter, setFilter] = useState<ComplianceStatus | undefined>();
  const [form, setForm] = useState<FormState>(EMPTY);
  const [editing, setEditing] = useState<number | "new" | null>(null);

  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const canPlan = canRequestJobs(me.data?.role);
  const report = useQuery({ queryKey: ["firmware", "compliance"], queryFn: () => api.compliance() });
  const baselines = useQuery({ queryKey: ["firmware", "baselines"], queryFn: api.listBaselines });

  const done = () => {
    setEditing(null);
    setForm(EMPTY);
    qc.invalidateQueries({ queryKey: ["firmware"] });
  };
  const save = useMutation({
    mutationFn: (f: FormState) =>
      editing === "new" || editing === null ? api.createBaseline(toInput(f)) : api.updateBaseline(editing, toInput(f)),
    onSuccess: done,
  });
  const remove = useMutation({ mutationFn: api.deleteBaseline, onSuccess: done });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    save.mutate(form);
  }

  const set = (key: keyof FormState) => (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value });
  const rows = (report.data?.devices ?? []).filter((d) => !filter || d.status === filter);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">Firmware</h1>
        <p className="text-sm text-slate-500">
          Compare running firmware with the approved versions in your baselines. Versions come from discovery.
        </p>
      </div>

      <div className="grid grid-cols-4 gap-3">
        {COMPLIANCE_STATUSES.map((s) => (
          <button
            key={s}
            onClick={() => setFilter(filter === s ? undefined : s)}
            aria-pressed={filter === s}
            className={`rounded-lg border-2 bg-white p-3 text-left shadow-sm ${cardStyles[s]} ${
              filter === s ? "ring-2 ring-slate-900" : ""
            }`}
          >
            <div className="text-2xl font-semibold">{report.data?.summary[s] ?? "–"}</div>
            <div className="text-sm">{complianceLabel[s]}</div>
          </button>
        ))}
      </div>

      <section className="rounded-lg bg-white p-4 shadow">
        <div className="mb-3 flex items-baseline justify-between">
          <h2 className="font-medium">Devices {filter && <span className="text-slate-500">· {complianceLabel[filter]}</span>}</h2>
          {filter && (
            <button onClick={() => setFilter(undefined)} className="text-sm text-sky-700 hover:underline">
              Show all
            </button>
          )}
        </div>
        {report.error && <p role="alert" className="text-sm text-red-600">{report.error.message}</p>}
        <table className="w-full text-sm">
          <thead className="text-left text-slate-500">
            <tr>
              {["Device", "Vendor", "Model", "Running", "Target", "Baseline", "Status", "Last discovered", ""].map((h) => (
                <th key={h} className="py-1 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr><td colSpan={9} className="py-3 text-slate-500">No devices.</td></tr>
            )}
            {rows.map((d) => (
              <tr key={d.device_id} className="border-t">
                <td className="py-1.5">
                  <Link to={`/devices/${d.device_id}`} className="text-sky-700 hover:underline">{d.hostname}</Link>
                </td>
                <td className="py-1.5">{d.vendor}</td>
                <td className="py-1.5">{d.model ?? "—"}</td>
                <td className="py-1.5 font-medium">{d.firmware_version ?? "—"}</td>
                <td className="py-1.5">{d.status === "non-compliant" ? d.target_version : ""}</td>
                <td className="py-1.5">{d.baseline_name ?? "—"}</td>
                <td className="py-1.5"><ComplianceBadge status={d.status} /></td>
                <td className="py-1.5 text-slate-600">{formatDate(d.last_discovered_at)}</td>
                <td className="py-1.5 text-right">
                  {canPlan && d.status === "non-compliant" && d.target_version && (
                    <Link
                      to={`/jobs/new?device=${d.device_id}&version=${encodeURIComponent(d.target_version)}`}
                      className="whitespace-nowrap text-emerald-700 hover:underline"
                    >
                      Upgrade
                    </Link>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <ImagesSection canManage={canManageFirmware(me.data?.role)} canPlan={canPlan} />

      <section className="rounded-lg bg-white p-4 shadow">
        <div className="mb-3 flex items-center justify-between">
          <div>
            <h2 className="font-medium">Baselines</h2>
            <p className="text-sm text-slate-500">
              The most specific baseline applies: exact model, then model pattern, then vendor only. The first
              approved version is the target.
            </p>
          </div>
          <button
            onClick={() => {
              setForm(EMPTY);
              setEditing(editing === "new" ? null : "new");
            }}
            className="rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700"
          >
            {editing === "new" ? "Cancel" : "Add baseline"}
          </button>
        </div>

        {editing !== null && (
          <form onSubmit={onSubmit} className="mb-4 space-y-3 rounded border border-slate-200 bg-slate-50 p-4">
            <div className="grid grid-cols-4 gap-3">
              <Field label="Name">
                <input className={inputClass} value={form.name} onChange={set("name")} required />
              </Field>
              <Field label="Vendor" hint="As shown on the device, e.g. Cisco">
                <input className={inputClass} value={form.vendor} onChange={set("vendor")} required />
              </Field>
              <Field label="Model pattern" hint="Optional. * matches anything, e.g. WS-C3750X-*">
                <input className={inputClass} value={form.model_pattern} onChange={set("model_pattern")} />
              </Field>
              <Field label="Device type" hint="Optional">
                <select className={inputClass} value={form.device_type} onChange={set("device_type")}>
                  <option value="">any</option>
                  {DEVICE_TYPES.map((t) => (
                    <option key={t}>{t}</option>
                  ))}
                </select>
              </Field>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Approved versions" hint="One per line or comma separated. The first is the target.">
                <textarea className={inputClass} rows={3} value={form.versions} onChange={set("versions")} required />
              </Field>
              <Field label="Notes">
                <textarea className={inputClass} rows={3} value={form.notes} onChange={set("notes")} />
              </Field>
            </div>
            <div className="flex items-center justify-end gap-3">
              {save.error && <p role="alert" className="text-sm text-red-600">{save.error.message}</p>}
              {editing !== "new" && (
                <button type="button" onClick={() => setEditing(null)} className="text-sm text-slate-600 hover:underline">
                  Cancel
                </button>
              )}
              <button
                disabled={save.isPending}
                className="rounded bg-emerald-700 px-3 py-1 text-sm text-white hover:bg-emerald-600 disabled:opacity-50"
              >
                Save
              </button>
            </div>
          </form>
        )}

        {remove.error && <p role="alert" className="text-sm text-red-600">{remove.error.message}</p>}
        <table className="w-full text-sm">
          <thead className="text-left text-slate-500">
            <tr>
              {["Name", "Applies to", "Approved versions", "Devices", "Behind", ""].map((h) => (
                <th key={h} className="py-1 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {baselines.data?.length === 0 && (
              <tr><td colSpan={6} className="py-3 text-slate-500">No baselines yet.</td></tr>
            )}
            {baselines.data?.map((b) => (
              <tr key={b.id} className="border-t align-top">
                <td className="py-1.5 font-medium" title={b.notes ?? undefined}>{b.name}</td>
                <td className="py-1.5">
                  {b.vendor}
                  {b.model_pattern && <span className="font-mono"> {b.model_pattern}</span>}
                  {b.device_type && <span className="text-slate-500"> ({b.device_type})</span>}
                </td>
                <td className="py-1.5">
                  <strong>{b.approved_versions[0]}</strong>
                  {b.approved_versions.length > 1 && (
                    <span className="text-slate-500">, {b.approved_versions.slice(1).join(", ")}</span>
                  )}
                </td>
                <td className="py-1.5">{b.device_count}</td>
                <td className={`py-1.5 ${b.non_compliant_count ? "font-medium text-red-700" : ""}`}>
                  {b.non_compliant_count}
                </td>
                <td className="space-x-3 py-1.5 text-right">
                  <button
                    onClick={() => {
                      setForm(fromBaseline(b));
                      setEditing(b.id);
                    }}
                    className="text-sky-700 hover:underline"
                  >
                    Edit
                  </button>
                  <button
                    onClick={() => confirm(`Delete baseline ${b.name}?`) && remove.mutate(b.id)}
                    className="text-red-700 hover:underline"
                  >
                    Delete
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
