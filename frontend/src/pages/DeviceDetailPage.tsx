import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { FirmwareSection } from "../components/FirmwareSection";
import { HardwareSection } from "../components/HardwareSection";
import { HealthBadge } from "../components/HealthBadge";
import { HealthSection } from "../components/HealthSection";
import { JobsSection } from "../components/JobsSection";
import { RunStatusBadge } from "../components/RunStatusBadge";
import { StatusBadge } from "../components/StatusBadge";
import { useDiscovery } from "../hooks/useDiscovery";
import { api } from "../services/api";
import type { DeviceUpdate } from "../types/api";
import { DeviceAlerts } from "../components/DeviceAlerts";
import { ComputeSection } from "../components/ComputeSection";
import { SanSection } from "../components/SanSection";
import { StorageSection } from "../components/StorageSection";
import { HciSection } from "../components/HciSection";
import { SwitchPortsSection } from "../components/SwitchPortsSection";
import { isComputePlatform, PLATFORM_LABEL } from "../utils/compute";
import { credentialSummary, formatDate, formatUptime, hasCredential } from "../utils/format";
import { canDiscover, canEditDevices } from "../utils/roles";
import { ConnectionTestPanel } from "../components/ConnectionTestPanel";

function Info({ label, value, mono }: { label: string; value: string | number | null | undefined; mono?: boolean }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-slate-500">{label}</dt>
      <dd className={`mt-0.5 ${mono ? "font-mono text-sm" : ""}`}>{value ?? "—"}</dd>
    </div>
  );
}

export function DeviceDetailPage() {
  const id = Number(useParams().id);
  const qc = useQueryClient();
  const device = useQuery({ queryKey: ["device", id], queryFn: () => api.getDevice(id) });
  const neighbors = useQuery({ queryKey: ["neighbors", id], queryFn: () => api.neighbors(id) });
  const credentials = useQuery({ queryKey: ["credentials"], queryFn: api.listCredentials });
  const platforms = useQuery({ queryKey: ["ssh-platforms"], queryFn: api.sshPlatforms, staleTime: Infinity });
  const apiPlatforms = useQuery({ queryKey: ["api-platforms"], queryFn: api.apiPlatforms, staleTime: Infinity });
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const { runs, discover, busy } = useDiscovery(id);

  const update = useMutation({
    mutationFn: (body: DeviceUpdate) => api.updateDevice(id, body),
    onSuccess: (d) => {
      qc.setQueryData(["device", id], d);
      qc.invalidateQueries({ queryKey: ["credentials"] });
    },
  });

  const connectionTest = useMutation({ mutationFn: () => api.testConnection(id) });

  const forgetKey = useMutation({
    mutationFn: () => api.forgetSshHostKey(id),
    onSuccess: (d) => qc.setQueryData(["device", id], d),
  });

  if (device.isLoading) return <p className="text-slate-500">Loading…</p>;
  if (device.error) return <p role="alert" className="text-red-600">{device.error.message}</p>;
  const d = device.data!;
  const noCredential = !hasCredential(d);
  const snmpCredentials = credentials.data?.filter((c) => c.kind.startsWith("snmp")) ?? [];
  const sshCredentials = credentials.data?.filter((c) => c.kind === "ssh") ?? [];
  const apiCredentials = credentials.data?.filter((c) => c.kind === "api") ?? [];
  const portInput = (field: "snmp_port" | "ssh_port" | "api_port", label: string) => (
    <label>
      {label}
      <input
        type="number"
        min={1}
        max={65535}
        defaultValue={d[field]}
        key={d[field]}
        onBlur={(e) => Number(e.target.value) !== d[field] && update.mutate({ [field]: Number(e.target.value) })}
        className="mt-1 block w-24 rounded border px-2 py-1"
      />
    </label>
  );

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between">
        <div>
          <Link to="/devices" className="text-sm text-slate-500 hover:underline">← Devices</Link>
          <h1 className="mt-1 flex items-center gap-3 text-xl font-semibold">
            {d.hostname} <StatusBadge status={d.status} />
            <span className="text-sm font-normal text-slate-500">health</span> <HealthBadge status={d.health_status} />
          </h1>
          <p className="font-mono text-sm text-slate-500">{d.management_ip}</p>
        </div>
        <div className="text-right">
          {canDiscover(me.data?.role) && (
            <button
              type="button"
              onClick={() => connectionTest.mutate()}
              disabled={connectionTest.isPending || noCredential}
              title={
                noCredential
                  ? "Assign an SNMP, SSH or API credential first"
                  : "Try SNMP, SSH and API step by step, without storing anything"
              }
              className="mr-2 rounded border border-slate-300 bg-white px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-50"
            >
              {connectionTest.isPending ? "Testing…" : "Test connections"}
            </button>
          )}
          <button
            onClick={() => discover.mutate()}
            disabled={busy || noCredential}
            title={noCredential ? "Assign an SNMP, SSH or API credential first" : undefined}
            className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 disabled:opacity-50"
          >
            {busy ? "Discovering…" : "Discover now"}
          </button>
          {discover.error && <p role="alert" className="mt-1 text-sm text-red-600">{discover.error.message}</p>}
        </div>
      </div>

      {d.last_discovery_error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">
          {d.status === "online" ? "Last discovery partly failed" : "Last discovery failed"}: {d.last_discovery_error}
        </p>
      )}

      <ConnectionTestPanel
        test={connectionTest.data}
        error={connectionTest.error}
        running={connectionTest.isPending}
        onClose={() => connectionTest.reset()}
      />

      <DeviceAlerts deviceId={id} />

      <section className="rounded-lg bg-white p-4 shadow">
        <h2 className="mb-3 font-medium">Discovery settings</h2>
        <p className="mb-3 text-sm text-slate-500">
          SNMP gives inventory, neighbours and health; SSH reads the CLI (show version, inventory, LLDP). With both, SNMP
          answers first and SSH fills the gaps. Storage arrays are read through their REST API (aggregates, SVMs, volumes
          and LUNs), which provisioning jobs also use.
        </p>
        <div className="flex flex-wrap items-end gap-4 text-sm">
          <label>
            SNMP credential
            <select
              className="mt-1 block w-72 rounded border px-2 py-1"
              value={d.credential_id ?? ""}
              onChange={(e) => update.mutate({ credential_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">— none —</option>
              {snmpCredentials.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} ({credentialSummary(c)})
                </option>
              ))}
            </select>
          </label>
          {portInput("snmp_port", "SNMP port")}
          <label>
            SSH credential
            <select
              className="mt-1 block w-72 rounded border px-2 py-1"
              value={d.ssh_credential_id ?? ""}
              onChange={(e) => update.mutate({ ssh_credential_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">— none —</option>
              {sshCredentials.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} ({credentialSummary(c)})
                </option>
              ))}
            </select>
          </label>
          <label>
            SSH platform
            <select
              className="mt-1 block w-36 rounded border px-2 py-1"
              value={d.ssh_platform ?? ""}
              onChange={(e) => update.mutate({ ssh_platform: e.target.value || null })}
            >
              <option value="">autodetect</option>
              {platforms.data?.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </label>
          {portInput("ssh_port", "SSH port")}
          <label
            className="flex items-center gap-2 pb-1"
            title="For old switches (IOS 12.x/15.x, older NX-OS, SAN-OS, Fabric OS) that only know SHA-1 key exchange, ssh-rsa host keys, 3DES or MD5. Modern algorithms are still tried first."
          >
            <input
              type="checkbox"
              checked={d.ssh_legacy_algorithms}
              onChange={(e) => update.mutate({ ssh_legacy_algorithms: e.target.checked })}
            />
            Allow legacy SSH algorithms
          </label>
          <div className="w-full text-sm" data-testid="ssh-host-key">
            <span className="text-slate-500">SSH host key: </span>
            {d.ssh_host_key_fingerprint ? (
              <>
                <span className="font-mono" title={d.ssh_host_key ?? undefined}>
                  {d.ssh_host_key?.split(" ")[0]} {d.ssh_host_key_fingerprint}
                </span>
                {d.ssh_host_key_seen_at && (
                  <span className="text-slate-500">
                    {" "}
                    · trusted since {new Date(d.ssh_host_key_seen_at).toLocaleString()}
                  </span>
                )}
                {canEditDevices(me.data?.role) && (
                  <button
                    type="button"
                    className="ml-3 rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100"
                    onClick={() => {
                      if (
                        window.confirm(
                          "Forget this SSH host key? Do this only if the device was replaced or re-keyed: the next discovery trusts whatever key it presents.",
                        )
                      )
                        forgetKey.mutate();
                    }}
                  >
                    Forget
                  </button>
                )}
              </>
            ) : (
              <span className="text-slate-500">
                not known yet — stored at the next SSH discovery and checked on every login after that
              </span>
            )}
            {forgetKey.error && <span className="ml-2 text-red-600">{forgetKey.error.message}</span>}
          </div>
          <label>
            API credential
            <select
              className="mt-1 block w-72 rounded border px-2 py-1"
              value={d.api_credential_id ?? ""}
              onChange={(e) => update.mutate({ api_credential_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">— none —</option>
              {apiCredentials.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} ({credentialSummary(c)})
                </option>
              ))}
            </select>
          </label>
          <label>
            API platform
            <select
              className="mt-1 block w-56 rounded border px-2 py-1"
              value={d.api_platform ?? ""}
              onChange={(e) => update.mutate({ api_platform: e.target.value || null })}
            >
              <option value="">default (NetApp ONTAP)</option>
              {apiPlatforms.data?.map((p) => (
                <option key={p} value={p}>
                  {PLATFORM_LABEL[p] ? `${PLATFORM_LABEL[p]} (${p})` : p}
                </option>
              ))}
            </select>
          </label>
          {portInput("api_port", "API port")}
          <label className="flex items-center gap-2 pb-1">
            <input
              type="checkbox"
              checked={d.api_verify_tls}
              onChange={(e) => update.mutate({ api_verify_tls: e.target.checked })}
            />
            Verify TLS certificate
          </label>
          {update.error && <p role="alert" className="text-red-600">{update.error.message}</p>}
        </div>
      </section>

      <section className="rounded-lg bg-white p-4 shadow">
        <h2 className="mb-3 font-medium">Inventory</h2>
        <dl className="grid grid-cols-4 gap-4">
          <Info label="Vendor" value={d.vendor} />
          <Info label="Model" value={d.model} />
          <Info label="Serial number" value={d.serial_number} mono />
          <Info label="Firmware" value={d.firmware_version} />
          <Info label="Type" value={d.device_type} />
          <Info label="System name" value={d.sys_name} />
          <Info label="Location" value={d.sys_location} />
          <Info label="Uptime" value={formatUptime(d.uptime_seconds)} />
          <Info label="Site / rack" value={[d.site, d.rack].filter(Boolean).join(" / ") || null} />
          <Info label="Plugin" value={d.discovery_plugin} />
          <Info label="Last discovered" value={formatDate(d.last_discovered_at)} />
          <Info label="sysObjectID" value={d.sys_object_id} mono />
        </dl>
        {d.sys_description && (
          <p className="mt-4 rounded bg-slate-50 p-2 font-mono text-xs text-slate-600">{d.sys_description}</p>
        )}
      </section>

      <HealthSection deviceId={id} />

      {d.api_platform === "hpe_simplivity" ? (
        <HciSection deviceId={id} />
      ) : isComputePlatform(d.api_platform) || d.device_type === "hypervisor" ? (
        <ComputeSection deviceId={id} />
      ) : (
        (d.api_credential_id != null || d.device_type === "storage") && <StorageSection deviceId={id} />
      )}
      {d.device_type === "san-switch" && <SanSection deviceId={id} />}

      <FirmwareSection deviceId={id} />

      <JobsSection deviceId={id} />

      <HardwareSection deviceId={id} />

      <SwitchPortsSection deviceId={id} />

      <section className="rounded-lg bg-white p-4 shadow">
        <div className="mb-3 flex items-baseline justify-between">
          <h2 className="font-medium">Neighbours ({neighbors.data?.length ?? 0})</h2>
          <Link to="/topology" className="text-sm text-sky-700 hover:underline">View on the topology map →</Link>
        </div>
        <table className="w-full text-sm">
          <thead className="text-left text-slate-500">
            <tr>
              {["Local port", "Neighbour", "Remote port", "Management IP", "Platform / chassis ID", "Via"].map((h) => (
                <th key={h} className="py-1 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {neighbors.data?.length === 0 && (
              <tr><td colSpan={6} className="py-3 text-slate-500">No neighbours found (yet).</td></tr>
            )}
            {neighbors.data?.map((n) => (
              <tr key={n.id} className="border-t">
                <td className="py-1.5 font-mono">{n.local_port ?? "—"}</td>
                <td className="py-1.5">
                  {n.remote_device_id ? (
                    <Link to={`/devices/${n.remote_device_id}`} className="text-sky-700 hover:underline">
                      {n.remote_system_name}
                    </Link>
                  ) : (
                    n.remote_system_name ?? "—"
                  )}
                </td>
                <td className="py-1.5 font-mono" title={n.remote_port_description ?? undefined}>{n.remote_port ?? "—"}</td>
                <td className="py-1.5 font-mono">{n.remote_management_ip ?? "—"}</td>
                <td className="py-1.5 font-mono">{n.remote_platform ?? n.remote_chassis_id ?? "—"}</td>
                <td className="py-1.5 uppercase text-slate-500">{n.protocol}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="rounded-lg bg-white p-4 shadow">
        <h2 className="mb-3 font-medium">Discovery history</h2>
        <table className="w-full text-sm">
          <thead className="text-left text-slate-500">
            <tr>
              {["Started", "Trigger", "Status", "Plugin", "Error"].map((h) => (
                <th key={h} className="py-1 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {runs.data?.length === 0 && (
              <tr><td colSpan={5} className="py-3 text-slate-500">Never discovered.</td></tr>
            )}
            {runs.data?.map((r) => (
              <tr key={r.id} className="border-t">
                <td className="py-1.5">{formatDate(r.started_at ?? r.created_at)}</td>
                <td className="py-1.5">{r.trigger}</td>
                <td className="py-1.5"><RunStatusBadge status={r.status} /></td>
                <td className="py-1.5">{r.plugin ?? "—"}</td>
                <td className="py-1.5 text-red-700">{r.error ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
