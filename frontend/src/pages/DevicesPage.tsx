import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { HealthBadge } from "../components/HealthBadge";
import { StatusBadge } from "../components/StatusBadge";
import { useDiscovery } from "../hooks/useDiscovery";
import { hasCredential } from "../utils/format";
import { api } from "../services/api";
import { DEFAULT_API_PORT, isComputePlatform, PLATFORM_LABEL } from "../utils/compute";
import { HEALTH_STATUSES, type Device, type DeviceCreate, type DeviceType, type HealthStatus } from "../types/api";

const DEVICE_TYPES: DeviceType[] = ["switch", "router", "firewall", "san-switch", "storage", "server", "hypervisor", "other"];
const EMPTY: DeviceCreate = {
  hostname: "",
  management_ip: "",
  vendor: "",
  device_type: "switch",
  snmp_port: 161,
  ssh_port: 22,
  api_port: 443,
  api_verify_tls: true,
};
const HEALTH_CARD: Record<HealthStatus, string> = {
  critical: "border-red-300 text-red-800",
  warning: "border-amber-300 text-amber-800",
  ok: "border-emerald-300 text-emerald-800",
  unknown: "border-slate-300 text-slate-600",
};

function DiscoverButton({ device }: { device: Device }) {
  const { discover, busy, latest } = useDiscovery(device.id);
  if (!hasCredential(device)) {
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
  const [health, setHealth] = useState<HealthStatus | undefined>();

  const devices = useQuery({
    queryKey: ["devices", search, health],
    queryFn: () => api.listDevices({ search, health }),
  });
  const summary = useQuery({ queryKey: ["health-summary"], queryFn: api.healthSummary });
  const credentials = useQuery({ queryKey: ["credentials"], queryFn: api.listCredentials });
  const platforms = useQuery({ queryKey: ["ssh-platforms"], queryFn: api.sshPlatforms, staleTime: Infinity });
  const apiPlatforms = useQuery({ queryKey: ["api-platforms"], queryFn: api.apiPlatforms, staleTime: Infinity });
  const snmpCredentials = credentials.data?.filter((c) => c.kind.startsWith("snmp")) ?? [];
  const sshCredentials = credentials.data?.filter((c) => c.kind === "ssh") ?? [];
  const apiCredentials = credentials.data?.filter((c) => c.kind === "api") ?? [];

  const create = useMutation({
    mutationFn: api.createDevice,
    onSuccess: () => {
      setForm(EMPTY);
      setShowForm(false);
      qc.invalidateQueries({ queryKey: ["devices"] });
      qc.invalidateQueries({ queryKey: ["credentials"] });
      qc.invalidateQueries({ queryKey: ["health-summary"] });
    },
  });
  const remove = useMutation({
    mutationFn: api.deleteDevice,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["devices"] });
      qc.invalidateQueries({ queryKey: ["health-summary"] });
    },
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
          <Link
            to="/topology?view=datacenter"
            className="rounded border px-3 py-1 text-sm text-slate-700 hover:bg-slate-100"
          >
            Data center diagram
          </Link>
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
              onChange={(e) => {
                const device_type = e.target.value as DeviceType;
                // A hypervisor device is reached through a virtualisation API (vCenter by default).
                const api_platform =
                  device_type === "hypervisor" && !isComputePlatform(form.api_platform)
                    ? "vmware_vcenter"
                    : form.api_platform;
                const api_port = DEFAULT_API_PORT[api_platform ?? ""] ?? form.api_port;
                setForm({ ...form, device_type, api_platform, api_port });
              }}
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
              {snmpCredentials.map((c) => (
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
          <label className="text-sm">
            SSH credential
            <select
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.ssh_credential_id ?? ""}
              onChange={(e) => setForm({ ...form, ssh_credential_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">— none —</option>
              {sshCredentials.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </label>
          <label className="text-sm">
            SSH platform
            <select
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.ssh_platform ?? ""}
              onChange={(e) => setForm({ ...form, ssh_platform: e.target.value || null })}
            >
              <option value="">autodetect</option>
              {platforms.data?.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </label>
          <label className="text-sm">
            SSH port
            <input
              type="number"
              min={1}
              max={65535}
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.ssh_port ?? 22}
              onChange={(e) => setForm({ ...form, ssh_port: Number(e.target.value) })}
            />
          </label>
          <label className="text-sm">
            API credential <span className="text-slate-400">(storage arrays, vCenter)</span>
            <select
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.api_credential_id ?? ""}
              onChange={(e) => setForm({ ...form, api_credential_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">— none —</option>
              {apiCredentials.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          </label>
          <label className="text-sm">
            API port
            <input
              type="number"
              min={1}
              max={65535}
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.api_port ?? 443}
              onChange={(e) => setForm({ ...form, api_port: Number(e.target.value) })}
            />
          </label>
          <label className="text-sm">
            API platform
            <select
              className="mt-1 w-full rounded border px-2 py-1"
              value={form.api_platform ?? ""}
              onChange={(e) => {
                const api_platform = e.target.value || null;
                const api_port = DEFAULT_API_PORT[api_platform ?? "netapp_ontap"] ?? form.api_port;
                setForm({ ...form, api_platform, api_port });
              }}
            >
              <option value="">default (netapp_ontap)</option>
              {apiPlatforms.data?.map((p) => (
                <option key={p} value={p}>
                  {PLATFORM_LABEL[p] ?? p}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 self-end pb-1 text-sm">
            <input
              type="checkbox"
              checked={form.api_verify_tls ?? true}
              onChange={(e) => setForm({ ...form, api_verify_tls: e.target.checked })}
            />
            Verify the API TLS certificate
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

      <div className="grid grid-cols-4 gap-3" aria-label="Health summary">
        {HEALTH_STATUSES.map((h) => (
          <button
            key={h}
            onClick={() => setHealth(health === h ? undefined : h)}
            aria-pressed={health === h}
            className={`rounded-lg border-l-4 bg-white px-4 py-3 text-left shadow ${HEALTH_CARD[h]} ${
              health === h ? "ring-2 ring-slate-900" : "hover:bg-slate-50"
            }`}
          >
            <div className="text-2xl font-semibold">{summary.data?.[h] ?? "–"}</div>
            <div className="text-xs uppercase tracking-wide">health {h}</div>
          </button>
        ))}
      </div>
      {health && (
        <p className="text-sm text-slate-600">
          Showing devices with health <strong>{health}</strong>.{" "}
          <button onClick={() => setHealth(undefined)} className="text-sky-700 hover:underline">Show all</button>
        </p>
      )}

      {devices.error && <p role="alert" className="text-red-600">{devices.error.message}</p>}
      {remove.error && <p role="alert" className="text-red-600">{remove.error.message}</p>}

      <table className="w-full overflow-hidden rounded-lg bg-white text-sm shadow">
        <thead className="bg-slate-100 text-left">
          <tr>
            {["Hostname", "IP", "Vendor", "Model", "Type", "Status", "Health", "Firmware", "Site", "", ""].map((h, i) => (
              <th key={i} className="px-3 py-2 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {devices.isLoading && (
            <tr><td colSpan={11} className="px-3 py-6 text-center text-slate-500">Loading…</td></tr>
          )}
          {devices.data?.items.length === 0 && (
            <tr><td colSpan={11} className="px-3 py-6 text-center text-slate-500">No devices yet.</td></tr>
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
              <td className="px-3 py-2"><HealthBadge status={d.health_status} /></td>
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
