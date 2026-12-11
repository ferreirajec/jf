import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../services/api";
import type { DeviceCreate, DeviceType } from "../types/api";

const DEVICE_TYPES: DeviceType[] = ["switch", "router", "firewall", "san-switch", "storage", "server", "other"];
const EMPTY: DeviceCreate = { hostname: "", management_ip: "", vendor: "", device_type: "switch" };

export function DevicesPage() {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [form, setForm] = useState<DeviceCreate>(EMPTY);
  const [showForm, setShowForm] = useState(false);

  const devices = useQuery({ queryKey: ["devices", search], queryFn: () => api.listDevices({ search }) });

  const create = useMutation({
    mutationFn: api.createDevice,
    onSuccess: () => {
      setForm(EMPTY);
      setShowForm(false);
      qc.invalidateQueries({ queryKey: ["devices"] });
    },
  });
  const remove = useMutation({
    mutationFn: api.deleteDevice,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["devices"] }),
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    create.mutate(form);
  }

  const field = (key: keyof DeviceCreate, label: string, required = false) => (
    <label className="text-sm">
      {label}
      <input
        className="mt-1 w-full rounded border px-2 py-1"
        value={(form[key] as string | undefined) ?? ""}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
        required={required}
      />
    </label>
  );

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">
          Devices {devices.data && <span className="text-slate-500">({devices.data.total})</span>}
        </h1>
        <div className="flex gap-2">
          <input
            placeholder="Search hostname or IP"
            className="rounded border px-2 py-1 text-sm"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <button
            onClick={() => setShowForm((v) => !v)}
            className="rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700"
          >
            {showForm ? "Cancel" : "Add device"}
          </button>
        </div>
      </div>

      {showForm && (
        <form onSubmit={onSubmit} className="grid grid-cols-3 gap-3 rounded-lg bg-white p-4 shadow">
          {field("hostname", "Hostname", true)}
          {field("management_ip", "Management IP", true)}
          {field("vendor", "Vendor", true)}
          <label className="text-sm">
            Type
            <select
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.device_type}
              onChange={(e) => setForm({ ...form, device_type: e.target.value as DeviceType })}
            >
              {DEVICE_TYPES.map((t) => (
                <option key={t}>{t}</option>
              ))}
            </select>
          </label>
          {field("model", "Model")}
          {field("site", "Site")}
          <div className="col-span-3 flex items-center justify-end gap-3">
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

      {devices.error && <p role="alert" className="text-red-600">{devices.error.message}</p>}
      {remove.error && <p role="alert" className="text-red-600">{remove.error.message}</p>}

      <table className="w-full overflow-hidden rounded-lg bg-white text-sm shadow">
        <thead className="bg-slate-100 text-left">
          <tr>
            {["Hostname", "IP", "Vendor", "Model", "Type", "Status", "Firmware", "Site", ""].map((h) => (
              <th key={h} className="px-3 py-2 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {devices.isLoading && (
            <tr><td colSpan={9} className="px-3 py-6 text-center text-slate-500">Loading…</td></tr>
          )}
          {devices.data?.items.length === 0 && (
            <tr><td colSpan={9} className="px-3 py-6 text-center text-slate-500">No devices yet.</td></tr>
          )}
          {devices.data?.items.map((d) => (
            <tr key={d.id} className="border-t">
              <td className="px-3 py-2 font-medium">{d.hostname}</td>
              <td className="px-3 py-2 font-mono">{d.management_ip}</td>
              <td className="px-3 py-2">{d.vendor}</td>
              <td className="px-3 py-2">{d.model ?? "—"}</td>
              <td className="px-3 py-2">{d.device_type}</td>
              <td className="px-3 py-2"><StatusBadge status={d.status} /></td>
              <td className="px-3 py-2">{d.firmware_version ?? "—"}</td>
              <td className="px-3 py-2">{d.site ?? "—"}</td>
              <td className="px-3 py-2 text-right">
                <button
                  onClick={() => confirm(`Delete ${d.hostname}?`) && remove.mutate(d.id)}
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
