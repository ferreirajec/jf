import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { StatusBadge } from "../components/StatusBadge";
import { useDiscovery } from "../hooks/useDiscovery";
import { api } from "../services/api";
import type { Device, DeviceCreate, DeviceType } from "../types/api";

const DEVICE_TYPES: DeviceType[] = ["switch", "router", "firewall", "san-switch", "storage", "server", "other"];
const EMPTY: DeviceCreate = { hostname: "", management_ip: "", vendor: "", device_type: "switch", snmp_port: 161 };

function DiscoverButton({ device }: { device: Device }) {
  const { discover, busy, latest } = useDiscovery(device.id);
  if (device.credential_id == null) {
    return <span className="text-xs text-slate-400" title="Assign a credential on the device page">no credential</span>;
  }
  return (
    <button
      onClick={() => discover.mutate()}
      disabled={busy}
      title={discover.error?.message ?? (latest?.status === "failed" ? latest.error ?? undefined : undefined)}
      className="text-sky-700 hover:underline disabled:text-slate-400 disabled:no-underline"
    >
      {busy ? "Discovering…" : "Discover"}
    </button>
  );
}

export function DevicesPage() {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [form, setForm] = useState<DeviceCreate>(EMPTY);
  const [showForm, setShowForm] = useState(false);

  const devices = useQuery({ queryKey: ["devices", search], queryFn: () => api.listDevices({ search }) });
  const credentials = useQuery({ queryKey: ["credentials"], queryFn: api.listCredentials });

  const create = useMutation({
    mutationFn: api.createDevice,
    onSuccess: () => {
      setForm(EMPTY);
      setShowForm(false);
      qc.invalidateQueries({ queryKey: ["devices"] });
      qc.invalidateQueries({ queryKey: ["credentials"] });
    },
  });
  const remove = useMutation({
    mutationFn: api.deleteDevice,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["devices"] }),
  });
  const discoverAll = useMutation({
    mutationFn: api.discoverAll,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["runs"] }),
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    create.mutate(form);
  }

  const field = (key: "hostname" | "management_ip" | "vendor" | "model" | "site", label: string, required = false) => (
    <label className="text-sm">
      {label}
      <input
        className="mt-1 w-full rounded border px-2 py-1"
        value={form[key] ?? ""}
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
        <div className="flex items-center gap-2">
          <input
            placeholder="Search hostname, IP or SNMP name"
            className="w-64 rounded border px-2 py-1 text-sm"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <button
            onClick={() => discoverAll.mutate()}
            disabled={discoverAll.isPending}
            className="rounded border border-slate-900 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50"
          >
            Discover all
          </button>
          <button
            onClick={() => setShowForm((v) => !v)}
            className="rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700"
          >
            {showForm ? "Cancel" : "Add device"}
          </button>
        </div>
      </div>
      {discoverAll.data && (
        <p className="text-sm text-slate-600">Discovery queued for {discoverAll.data.queued} device(s).</p>
      )}
      {discoverAll.error && <p role="alert" className="text-sm text-red-600">{discoverAll.error.message}</p>}

      {showForm && (
        <form onSubmit={onSubmit} className="grid grid-cols-4 gap-3 rounded-lg bg-white p-4 shadow">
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
          <label className="text-sm">
            SNMP credential
            <select
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.credential_id ?? ""}
              onChange={(e) => setForm({ ...form, credential_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">— none —</option>
              {credentials.data?.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </label>
          <label className="text-sm">
            SNMP port
            <input
              type="number"
              min={1}
              max={65535}
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.snmp_port ?? 161}
              onChange={(e) => setForm({ ...form, snmp_port: Number(e.target.value) })}
            />
          </label>
          <div className="col-span-4 flex items-center justify-end gap-3">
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
            {["Hostname", "IP", "Vendor", "Model", "Type", "Status", "Firmware", "Site", "", ""].map((h, i) => (
              <th key={i} className="px-3 py-2 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {devices.isLoading && (
            <tr><td colSpan={10} className="px-3 py-6 text-center text-slate-500">Loading…</td></tr>
          )}
          {devices.data?.items.length === 0 && (
            <tr><td colSpan={10} className="px-3 py-6 text-center text-slate-500">No devices yet.</td></tr>
          )}
          {devices.data?.items.map((d) => (
            <tr key={d.id} className="border-t">
              <td className="px-3 py-2 font-medium">
                <Link to={`/devices/${d.id}`} className="text-sky-700 hover:underline">{d.hostname}</Link>
              </td>
              <td className="px-3 py-2 font-mono">{d.management_ip}</td>
              <td className="px-3 py-2">{d.vendor}</td>
              <td className="px-3 py-2">{d.model ?? "—"}</td>
              <td className="px-3 py-2">{d.device_type}</td>
              <td className="px-3 py-2"><StatusBadge status={d.status} /></td>
              <td className="px-3 py-2">{d.firmware_version ?? "—"}</td>
              <td className="px-3 py-2">{d.site ?? "—"}</td>
              <td className="px-3 py-2"><DiscoverButton device={d} /></td>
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
