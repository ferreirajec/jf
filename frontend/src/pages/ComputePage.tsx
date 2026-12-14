import { useQuery } from "@tanstack/react-query";
import { Fragment, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { StatusBadge } from "../components/StatusBadge";
import { UsageBar } from "../components/UsageBar";
import { api } from "../services/api";
import type {
  ComputeConnection,
  ComputeHost,
  ComputeVm,
  ConnectionKind,
  HciFinding,
  HciHost,
  HciOverview,
  HciSeverity,
  PowerState,
} from "../types/api";
import {
  CHECK_STYLE,
  HCI_AREAS,
  POWER_STYLE,
  PLATFORM_LABEL,
  STATUS_STYLE,
  areaStatus,
  badDisks,
  confirmed,
  connectionMatches,
  countConnections,
  featureLevel,
  formatMhz,
  formatSpeed,
  location,
  ovcHealthy,
  peerLabel,
  viaLabel,
} from "../utils/compute";
import { formatDate } from "../utils/format";
import { formatCapacity } from "../utils/storage";
import { vlanText } from "../utils/datacenter";
import { portVlans } from "../utils/switchports";

const TABS = [
  ["overview", "Overview"],
  ["hosts", "Hosts"],
  ["vms", "Virtual machines"],
  ["datastores", "Datastores"],
  ["networks", "Networks"],
  ["connections", "Connections"],
  ["hci", "HCI (SimpliVity)"],
] as const;
type Tab = (typeof TABS)[number][0];
const VM_PAGE = 100;

function Stat({ label, value, detail }: { label: string; value: ReactNode; detail?: ReactNode }) {
  return (
    <div className="rounded-lg bg-white p-4 shadow">
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className="text-2xl font-semibold">{value}</div>
      {detail && <div className="text-xs text-slate-500">{detail}</div>}
    </div>
  );
}

function Power({ state }: { state: PowerState | string | null }) {
  const s = (state ?? "unknown") as PowerState;
  return <span className={`rounded px-1.5 py-0.5 text-xs ${POWER_STYLE[s] ?? POWER_STYLE.unknown}`}>{s}</span>;
}

function Th({ children }: { children?: ReactNode }) {
  return <th className="py-1.5 pr-3 font-medium">{children}</th>;
}

function Table({ head, children, label }: { head: ReactNode[]; children: ReactNode; label: string }) {
  return (
    <div className="overflow-x-auto rounded-lg bg-white p-4 shadow">
      <table className="w-full text-left text-sm" aria-label={label}>
        <thead className="text-xs uppercase tracking-wide text-slate-500">
          <tr>
            {head.map((h, i) => (
              <Th key={i}>{h}</Th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

function DeviceLink({ id, name }: { id: number | null; name: string | null }) {
  if (id == null) return <span className="text-slate-600">{name ?? "—"}</span>;
  return (
    <Link to={`/devices/${id}`} className="text-sky-700 hover:underline">
      {name ?? `device ${id}`}
    </Link>
  );
}

// --- overview ---------------------------------------------------------------------------

function Overview({ deviceId }: { deviceId: string }) {
  const summary = useQuery({ queryKey: ["compute", "summary"], queryFn: api.computeSummary });
  const clusters = useQuery({
    queryKey: ["compute", "clusters", deviceId],
    queryFn: () => api.computeClusters(deviceId || undefined),
  });
  const s = summary.data;
  if (!s) return null;
  const managers = deviceId ? s.managers.filter((m) => String(m.device_id) === deviceId) : s.managers;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Stat
          label="Hosts"
          value={s.hosts}
          detail={[
            `${s.clusters} cluster(s)`,
            s.hosts_maintenance > 0 && `${s.hosts_maintenance} in maintenance`,
            s.hosts_disconnected > 0 && `${s.hosts_disconnected} not connected`,
          ]
            .filter(Boolean)
            .join(" · ")}
        />
        <Stat label="Virtual machines" value={s.vms} detail={`${s.vms_on} powered on · ${s.templates} template(s)`} />
        <Stat label="vCPU / cores" value={`${s.vcpus} / ${s.cpu_cores}`} detail="vCPUs of powered-on VMs per physical core" />
        <Stat
          label="Memory"
          value={formatCapacity(s.vm_memory_bytes)}
          detail={`configured on powered-on VMs, of ${formatCapacity(s.memory_bytes)} in the hosts`}
        />
        <Stat
          label="Datastores"
          value={s.datastores}
          detail={
            s.datastore_capacity_bytes > 0 && (
              <UsageBar
                used={s.datastore_capacity_bytes - s.datastore_free_bytes}
                size={s.datastore_capacity_bytes}
                limit={85}
              />
            )
          }
        />
      </div>

      <Table
        label="Virtualisation managers"
        head={["Manager", "Platform", "Version", "Status", "Clusters", "Hosts", "VMs (on)", "Discovered"]}
      >
        {managers.map((m) => (
          <tr key={m.device_id} className="border-t align-top">
            <td className="py-1.5 pr-3">
              <DeviceLink id={m.device_id} name={m.hostname} />
              <div className="text-xs text-slate-500">{m.management_ip}</div>
            </td>
            <td className="pr-3">{PLATFORM_LABEL[m.platform ?? ""] ?? m.platform}</td>
            <td className="pr-3">{[m.model, m.version].filter(Boolean).join(" ") || "—"}</td>
            <td className="pr-3">
              <StatusBadge status={m.status} />
              {m.last_discovery_error && <div className="mt-1 max-w-sm text-xs text-red-600">{m.last_discovery_error}</div>}
            </td>
            <td className="pr-3">{m.clusters}</td>
            <td className="pr-3">{m.hosts}</td>
            <td className="pr-3">
              {m.vms} ({m.vms_on})
            </td>
            <td className="pr-3 text-xs text-slate-500">{formatDate(m.last_discovered_at)}</td>
          </tr>
        ))}
      </Table>

      {clusters.data && clusters.data.length > 0 && (
        <Table label="Clusters" head={["Cluster", "Datacenter", "Hosts", "VMs", "CPU", "Memory", "HA", "DRS"]}>
          {clusters.data.map((c) => (
            <tr key={c.id} className="border-t">
              <td className="py-1.5 pr-3 font-medium">{c.name}</td>
              <td className="pr-3">{c.datacenter}</td>
              <td className="pr-3">{c.host_count ?? "—"}</td>
              <td className="pr-3">{c.vm_count}</td>
              <td className="pr-3">{formatMhz(c.cpu_mhz)}</td>
              <td className="pr-3">{formatCapacity(c.memory_bytes)}</td>
              <td className="pr-3">{c.ha_enabled == null ? "—" : c.ha_enabled ? "on" : "off"}</td>
              <td className="pr-3">{c.drs_enabled == null ? "—" : c.drs_enabled ? "on" : "off"}</td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}

// --- hosts ------------------------------------------------------------------------------

function HostDetail({ host, links }: { host: ComputeHost; links: ComputeConnection[] }) {
  const linkOf = (port: string) => links.find((c) => c.source_port === port);
  return (
    <div className="grid gap-4 bg-slate-50 p-3 lg:grid-cols-2">
      <div>
        <h3 className="mb-1 text-xs font-semibold uppercase text-slate-500">Physical NICs</h3>
        <table className="w-full text-xs" aria-label={`NICs of ${host.name}`}>
          <tbody>
            {host.nics.map((n) => {
              const c = linkOf(n.name);
              return (
                <tr key={n.name} className="border-t">
                  <td className="py-1 pr-2 font-mono">{n.name}</td>
                  <td className="pr-2 font-mono text-slate-500">{n.mac}</td>
                  <td className="pr-2">{n.link_up === false ? <span className="text-red-600">down</span> : formatSpeed(n.speed_mbps)}</td>
                  <td className="pr-2">
                    {n.switch ?? "—"}
                    {(n.roles?.length || n.vlans?.length) ? (
                      <span className="block text-slate-500" title={n.portgroups?.join(", ")}>
                        {[n.roles?.join(", "), vlanText(n.vlans, 4)].filter(Boolean).join(" · ")}
                      </span>
                    ) : null}
                  </td>
                  <td className="pr-2">
                    {c?.status === "matched" ? (
                      <>
                        <DeviceLink id={c.target_device_id} name={c.target_name} /> {c.target_port}
                      </>
                    ) : (
                      peerLabel(n) || <span className="text-slate-400">not seen</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div>
        <h3 className="mb-1 text-xs font-semibold uppercase text-slate-500">Storage adapters</h3>
        <table className="w-full text-xs" aria-label={`HBAs of ${host.name}`}>
          <tbody>
            {host.hbas.map((a) => {
              const c = a.kind === "iscsi" ? undefined : linkOf(a.name);
              const sessions = links.filter((x) => x.kind === "iscsi" && x.source_port === a.name);
              return (
                <tr key={a.name} className="border-t">
                  <td className="py-1 pr-2 font-mono">{a.name}</td>
                  <td className="pr-2">{a.kind}</td>
                  <td className="pr-2 font-mono text-slate-500">{a.wwpn ?? a.iqn ?? ""}</td>
                  <td className="pr-2">{a.model}</td>
                  <td className="pr-2">
                    {sessions.map((x) => (
                      <span key={x.source_detail} className="block">
                        <span className="font-mono">{x.source_detail}</span>
                        {x.status === "matched" ? (
                          <>
                            {" → "}
                            <DeviceLink id={x.target_device_id} name={x.target_name} />{" "}
                            {[x.target_detail, x.target_port].filter(Boolean).join(":")}
                          </>
                        ) : (
                          <span className="text-slate-400"> {x.status}</span>
                        )}
                      </span>
                    ))}
                    {!!a.bound_nics?.length && <span className="block text-slate-500">bound: {a.bound_nics.join(", ")}</span>}
                    {c?.status === "matched" && (
                      <>
                        <DeviceLink id={c.target_device_id} name={c.target_name} /> {c.target_port}
                      </>
                    )}
                    {!c && sessions.length === 0 && a.status}
                    {c && c.status !== "matched" && <span className="text-slate-400">{c.status}</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {!!host.vmkernels?.length && (
          <>
            <h3 className="mb-1 mt-3 text-xs font-semibold uppercase text-slate-500">
              Host interfaces (VMkernel / vNIC)
            </h3>
            <table className="w-full text-xs" aria-label={`Host interfaces of ${host.name}`}>
              <tbody>
                {host.vmkernels.map((v) => (
                  <tr key={v.name} className="border-t">
                    <td className="py-1 pr-2 font-mono">{v.name}</td>
                    <td className="pr-2 font-mono text-slate-500">{v.ip ?? "—"}</td>
                    <td className="pr-2">{v.portgroup}</td>
                    <td className="pr-2">{v.vlan ? `VLAN ${v.vlan}` : "untagged"}</td>
                    <td className="pr-2">{v.services.join(", ") || "—"}</td>
                    <td className="pr-2 font-mono text-slate-500">{v.uplinks.join(", ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
        <dl className="mt-3 grid grid-cols-2 gap-1 text-xs">
          <dt className="text-slate-500">BIOS UUID</dt>
          <dd className="font-mono">{host.uuid ?? "—"}</dd>
          <dt className="text-slate-500">CPU</dt>
          <dd>
            {host.cpu_model} · {host.cpu_sockets}×, {host.cpu_cores} cores, {host.cpu_threads} threads
          </dd>
          <dt className="text-slate-500">Hypervisor</dt>
          <dd>{host.hypervisor}</dd>
        </dl>
      </div>
    </div>
  );
}

function Hosts({ deviceId }: { deviceId: string }) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const hosts = useQuery({
    queryKey: ["compute", "hosts", deviceId, q],
    queryFn: () => api.computeHosts({ device_id: deviceId || undefined, q: q || undefined }),
  });
  const links = useQuery({
    queryKey: ["compute", "connections", deviceId],
    queryFn: () => api.computeConnections({ device_id: deviceId || undefined }),
  });
  return (
    <div className="space-y-3">
      <input
        className="w-72 rounded border px-2 py-1 text-sm"
        placeholder="Search name, serial, model, IP"
        aria-label="Search hosts"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      <Table
        label="Hosts"
        head={["Host", "Cluster", "Hardware", "Serial", "CPU", "Memory", "Version", "State", "VMs"]}
      >
        {hosts.data?.map((h) => (
          <Fragment key={h.id}>
            <tr className="border-t align-top">
              <td className="py-1.5 pr-3">
                <button
                  className="text-left font-medium text-sky-700 hover:underline"
                  aria-expanded={open === h.id}
                  onClick={() => setOpen(open === h.id ? null : h.id)}
                >
                  {h.name}
                </button>
                <div className="text-xs text-slate-500">{h.management_ip}</div>
              </td>
              <td className="pr-3">{h.cluster ?? <span className="text-slate-400">standalone</span>}</td>
              <td className="pr-3">
                {h.vendor} {h.model}
              </td>
              <td className="pr-3 font-mono text-xs">
                {h.server_device_id != null ? (
                  <Link to={`/devices/${h.server_device_id}`} className="text-sky-700 hover:underline" title="Server in the inventory">
                    {h.serial_number}
                  </Link>
                ) : (
                  (h.serial_number ?? "—")
                )}
              </td>
              <td className="pr-3">
                {h.cpu_cores == null ? "—" : `${h.cpu_cores} cores · ${formatMhz(h.cpu_mhz)}`}
              </td>
              <td className="pr-3">{formatCapacity(h.memory_bytes)}</td>
              <td className="pr-3">{h.version ?? "—"}</td>
              <td className="pr-3">
                {h.maintenance ? (
                  <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-800">maintenance</span>
                ) : h.connection_state && h.connection_state !== "connected" ? (
                  <span className="rounded bg-red-100 px-1.5 py-0.5 text-xs text-red-700">{h.connection_state}</span>
                ) : (
                  <Power state={h.power_state} />
                )}
              </td>
              <td className="pr-3">
                <Link to={`/compute?tab=vms&host=${encodeURIComponent(h.name)}`} className="text-sky-700 hover:underline">
                  {h.vm_count}
                </Link>
              </td>
            </tr>
            {open === h.id && (
              <tr>
                <td colSpan={9}>
                  <HostDetail host={h} links={(links.data ?? []).filter((c) => c.source === h.name)} />
                </td>
              </tr>
            )}
          </Fragment>
        ))}
      </Table>
    </div>
  );
}

// --- virtual machines ----------------------------------------------------------------------

function VmDetail({ vm }: { vm: ComputeVm }) {
  return (
    <div className="grid gap-4 bg-slate-50 p-3 text-xs lg:grid-cols-3">
      <dl className="grid grid-cols-2 gap-1">
        <dt className="text-slate-500">Location</dt>
        <dd>{location([vm.datacenter, vm.folder])}</dd>
        <dt className="text-slate-500">Guest host name</dt>
        <dd>{vm.guest_hostname ?? "—"}</dd>
        <dt className="text-slate-500">BIOS UUID</dt>
        <dd className="font-mono">{vm.uuid ?? "—"}</dd>
        <dt className="text-slate-500">Hardware</dt>
        <dd>{vm.version ?? "—"}</dd>
        <dt className="text-slate-500">Guest tools</dt>
        <dd>{vm.tools_status ?? "—"}</dd>
        <dt className="text-slate-500">Storage used</dt>
        <dd>
          {formatCapacity(vm.used_bytes)} of {formatCapacity(vm.provisioned_bytes)}
        </dd>
      </dl>
      <table aria-label={`NICs of ${vm.name}`}>
        <tbody>
          {vm.nics.map((n) => (
            <tr key={n.label} className="border-t">
              <td className="py-1 pr-2">{n.label}</td>
              <td className="pr-2 font-mono text-slate-500">{n.mac}</td>
              <td className="pr-2">{n.network ?? "—"}</td>
              <td className="pr-2">{n.connected === false ? "disconnected" : n.ip_addresses.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <table aria-label={`Disks of ${vm.name}`}>
        <tbody>
          {vm.disks.map((d) => (
            <tr key={d.label} className="border-t">
              <td className="py-1 pr-2">{d.label}</td>
              <td className="pr-2">{formatCapacity(d.size_bytes)}</td>
              <td className="pr-2">{d.datastore}</td>
              <td className="pr-2 text-slate-500">{d.thin ? "thin" : d.thin === false ? "thick" : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Vms({ deviceId, params, setParam }: { deviceId: string; params: URLSearchParams; setParam: (k: string, v: string) => void }) {
  const [text, setText] = useState(params.get("q") ?? "");
  const [open, setOpen] = useState<number | null>(null);
  const [page, setPage] = useState(0);
  const filters = {
    device_id: deviceId || undefined,
    host: params.get("host") || undefined,
    cluster: params.get("cluster") || undefined,
    datastore: params.get("datastore") || undefined,
    network: params.get("network") || undefined,
    power_state: params.get("power") || undefined,
    templates: params.get("templates") || undefined,
    q: params.get("q") || undefined,
  };
  const vms = useQuery({
    queryKey: ["compute", "vms", filters, page],
    queryFn: () => api.computeVms(filters, VM_PAGE, page * VM_PAGE),
  });
  const total = vms.data?.total ?? 0;
  const scoped = (["host", "cluster", "datastore", "network"] as const).filter((k) => filters[k]);
  const set = (k: string, v: string) => {
    setPage(0);
    setParam(k, v);
  };

  return (
    <div className="space-y-3">
      <form
        className="flex flex-wrap items-center gap-2 text-sm"
        onSubmit={(e) => {
          e.preventDefault();
          set("q", text.trim());
        }}
      >
        <input
          className="w-72 rounded border px-2 py-1"
          placeholder="Name, guest host name, IP, MAC, UUID"
          aria-label="Search virtual machines"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <button className="rounded bg-slate-800 px-3 py-1 text-white">Search</button>
        <select
          className="rounded border px-2 py-1"
          aria-label="Power state"
          value={filters.power_state ?? ""}
          onChange={(e) => set("power", e.target.value)}
        >
          <option value="">any power state</option>
          <option value="on">on</option>
          <option value="off">off</option>
          <option value="suspended">suspended</option>
        </select>
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={!!filters.templates} onChange={(e) => set("templates", e.target.checked ? "true" : "")} />
          templates
        </label>
        {scoped.map((k) => (
          <span key={k} className="rounded bg-sky-100 px-2 py-0.5 text-sky-800">
            {k}: {filters[k]}{" "}
            <button type="button" aria-label={`Clear ${k}`} onClick={() => set(k, "")}>
              ×
            </button>
          </span>
        ))}
        <span className="ml-auto text-slate-500">{total} VM(s)</span>
      </form>
      <Table
        label="Virtual machines"
        head={["VM", "Power", "Host", "Guest OS", "IP addresses", "vCPU", "Memory", "Provisioned", "Manager"]}
      >
        {vms.data?.items.map((v) => (
          <Fragment key={v.id}>
            <tr className="border-t align-top">
              <td className="py-1.5 pr-3">
                <button
                  className="text-left font-medium text-sky-700 hover:underline"
                  aria-expanded={open === v.id}
                  onClick={() => setOpen(open === v.id ? null : v.id)}
                >
                  {v.name}
                </button>
                {v.cluster && <div className="text-xs text-slate-500">{v.cluster}</div>}
              </td>
              <td className="pr-3">
                <Power state={v.power_state} />
              </td>
              <td className="pr-3">{v.host ?? "—"}</td>
              <td className="pr-3">{v.guest_os ?? "—"}</td>
              <td className="pr-3 font-mono text-xs">{v.ip_addresses.join(", ") || "—"}</td>
              <td className="pr-3">{v.cpu_count ?? "—"}</td>
              <td className="pr-3">{formatCapacity(v.memory_bytes)}</td>
              <td className="pr-3">{formatCapacity(v.provisioned_bytes)}</td>
              <td className="pr-3 text-xs text-slate-500">{v.manager}</td>
            </tr>
            {open === v.id && (
              <tr>
                <td colSpan={9}>
                  <VmDetail vm={v} />
                </td>
              </tr>
            )}
          </Fragment>
        ))}
      </Table>
      {total > VM_PAGE && (
        <div className="flex items-center gap-3 text-sm">
          <button className="rounded border px-2 py-1 disabled:opacity-40" disabled={page === 0} onClick={() => setPage(page - 1)}>
            Previous
          </button>
          <span>
            {page * VM_PAGE + 1}–{Math.min((page + 1) * VM_PAGE, total)} of {total}
          </span>
          <button
            className="rounded border px-2 py-1 disabled:opacity-40"
            disabled={(page + 1) * VM_PAGE >= total}
            onClick={() => setPage(page + 1)}
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
}

// --- datastores and networks -------------------------------------------------------------

function Datastores({ deviceId, links }: { deviceId: string; links: ComputeConnection[] }) {
  const stores = useQuery({
    queryKey: ["compute", "datastores", deviceId],
    queryFn: () => api.computeDatastores(deviceId || undefined),
  });
  return (
    <Table label="Datastores" head={["Datastore", "Type", "Capacity", "Used", "Backed by", "Storage", "Hosts", "VMs"]}>
      {stores.data?.map((d) => {
        const backing = links.filter((c) => c.source === d.name && c.manager_id === d.device_id);
        return (
          <tr key={d.id} className="border-t align-top">
            <td className="py-1.5 pr-3 font-medium">
              {d.name}
              {d.accessible === false && <span className="ml-1 text-xs text-red-600">inaccessible</span>}
            </td>
            <td className="pr-3">{d.kind ?? "—"}</td>
            <td className="pr-3">{formatCapacity(d.capacity_bytes)}</td>
            <td className="w-40 pr-3">
              <UsageBar
                used={d.capacity_bytes != null && d.free_bytes != null ? d.capacity_bytes - d.free_bytes : null}
                size={d.capacity_bytes}
                limit={85}
              />
            </td>
            <td className="pr-3 font-mono text-xs">
              {d.remote_path ? `${d.remote_host}:${d.remote_path}` : d.devices.join(" ") || "—"}
            </td>
            <td className="pr-3">
              {backing.map((c, i) => (
                <div key={i}>
                  {c.status === "matched" ? (
                    <>
                      <DeviceLink id={c.target_device_id} name={c.target_name} />{" "}
                      <span className="text-xs text-slate-500">
                        {[c.target_detail, c.target_port].filter(Boolean).join(" · ")}
                      </span>
                    </>
                  ) : (
                    <span className={`rounded px-1.5 py-0.5 text-xs ${STATUS_STYLE[c.status]}`}>{c.status}</span>
                  )}
                </div>
              ))}
            </td>
            <td className="pr-3">{d.hosts.length}</td>
            <td className="pr-3">
              <Link to={`/compute?tab=vms&datastore=${encodeURIComponent(d.name)}`} className="text-sky-700 hover:underline">
                {d.vm_count}
              </Link>
            </td>
          </tr>
        );
      })}
    </Table>
  );
}

function Networks({ deviceId }: { deviceId: string }) {
  const nets = useQuery({
    queryKey: ["compute", "networks", deviceId],
    queryFn: () => api.computeNetworks(deviceId || undefined),
  });
  return (
    <Table label="Networks" head={["Network", "Kind", "Switch", "VLAN", "Hosts", "VMs", "Manager"]}>
      {nets.data?.map((n) => (
        <tr key={n.id} className="border-t">
          <td className="py-1.5 pr-3 font-medium">{n.name}</td>
          <td className="pr-3">{n.kind}</td>
          <td className="pr-3">{n.switch ?? "—"}</td>
          <td className="pr-3">{n.vlan ?? "—"}</td>
          <td className="pr-3">{n.hosts.length}</td>
          <td className="pr-3">
            <Link to={`/compute?tab=vms&network=${encodeURIComponent(n.name)}`} className="text-sky-700 hover:underline">
              {n.vm_count}
            </Link>
          </td>
          <td className="pr-3 text-xs text-slate-500">{n.manager}</td>
        </tr>
      ))}
    </Table>
  );
}

// --- connections -------------------------------------------------------------------------

const KIND_LABEL: Record<ConnectionKind, string> = {
  network: "Host NIC → switch port",
  san: "FC HBA → SAN switch port",
  iscsi: "iSCSI adapter → array target (LIF)",
  storage: "Datastore → storage array",
};

function Connections({ rows }: { rows: ComputeConnection[] }) {
  const [kind, setKind] = useState<"" | ConnectionKind>("");
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const shown = rows.filter(
    (c) => (!kind || c.kind === kind) && (!status || c.status === status) && connectionMatches(c, q),
  );
  const counts = countConnections(rows.filter((c) => !kind || c.kind === kind));
  return (
    <div className="space-y-3">
      <p className="text-sm text-slate-500">
        Built from what discovery stored: the hosts' own CDP/LLDP view of their NICs, the switches' neighbour tables, the
        SAN switches' fabric logins and the storage arrays' volumes and LUN serial numbers. Discover the switches, SAN
        switches and arrays too for the far ends to be found.
      </p>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <select className="rounded border px-2 py-1" aria-label="Kind" value={kind} onChange={(e) => setKind(e.target.value as ConnectionKind | "")}>
          <option value="">all connections</option>
          {(Object.keys(KIND_LABEL) as ConnectionKind[]).map((k) => (
            <option key={k} value={k}>
              {KIND_LABEL[k]}
            </option>
          ))}
        </select>
        <select className="rounded border px-2 py-1" aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">any status</option>
          <option value="matched">matched</option>
          <option value="unmatched">unmatched</option>
          <option value="down">down</option>
          <option value="ambiguous">ambiguous</option>
        </select>
        <input
          className="w-64 rounded border px-2 py-1"
          placeholder="Host, port, MAC, WWPN, switch"
          aria-label="Search connections"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <span className="ml-auto text-slate-500">
          {counts.matched} of {counts.total} matched
          {counts.problems > 0 && <span className="ml-2 text-amber-700">{counts.problems} down or ambiguous</span>}
          {counts.vlanIssues > 0 && (
            <span className="ml-2 text-fuchsia-700">{counts.vlanIssues} VLAN mismatch{counts.vlanIssues > 1 ? "es" : ""}</span>
          )}
        </span>
      </div>
      <Table label="Connections" head={["", "From", "Port", "MAC / WWPN / export", "To", "Port / volume", "", "Found by", "Status"]}>
        {shown.map((c, i) => (
          <tr key={i} className="border-t">
            <td className="py-1.5 pr-3 text-xs text-slate-500">{c.kind}</td>
            <td className="pr-3">{c.source}</td>
            <td className="pr-3 font-mono text-xs">{c.source_port}</td>
            <td className="pr-3 font-mono text-xs text-slate-500">{c.source_detail}</td>
            <td className="pr-3">{c.target_name || c.target_device_id ? <DeviceLink id={c.target_device_id} name={c.target_name} /> : "—"}</td>
            <td className="pr-3 font-mono text-xs">{c.target_port}</td>
            <td className="pr-3 text-xs text-slate-500">
              {[c.target_detail, vlanText(c.vlans, 6), c.kind === "network" ? c.roles?.join(", ") : ""]
                .filter(Boolean)
                .join(" · ")}
              {c.switch_port && <span className="block">switch port: {portVlans(c.switch_port)}</span>}
              {(c.issues ?? []).map((i) => (
                <span key={i} className="block text-fuchsia-800">
                  ⚠ {i}
                </span>
              ))}
            </td>
            <td className="pr-3 text-xs">
              {viaLabel(c.via)}
              {confirmed(c) && <span className="ml-1 text-emerald-700" title="Seen from both ends">✓✓</span>}
            </td>
            <td className="pr-3">
              <span className={`rounded px-1.5 py-0.5 text-xs ${STATUS_STYLE[c.status]}`}>{c.status}</span>
            </td>
          </tr>
        ))}
      </Table>
    </div>
  );
}

// --- HCI (HPE SimpliVity) -----------------------------------------------------------------

function Check({ severity, children }: { severity: HciSeverity | null; children?: ReactNode }) {
  if (severity == null) return <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-500">—</span>;
  return <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${CHECK_STYLE[severity]}`}>{children ?? severity}</span>;
}

function Arbiter({ c }: { c: HciOverview["clusters"][number] }) {
  const configured = c.arbiter_configured ?? !!c.arbiter_address;
  if (!configured) {
    const nodes = c.members.length;
    const required = c.arbiter_required ?? nodes === 2;
    return required ? <Check severity="error">not configured</Check> : <span className="text-slate-500">not needed</span>;
  }
  return (
    <span>
      {c.arbiter_address}{" "}
      {c.arbiter_connected === false ? (
        <Check severity="error">disconnected</Check>
      ) : c.arbiter_connected ? (
        <Check severity="ok">connected</Check>
      ) : null}
    </span>
  );
}

function NodeVersion({ h, clusterVersion }: { h: HciHost; clusterVersion: string | null }) {
  const level = featureLevel(h);
  const state = (h.upgrade_state ?? "").toLowerCase();
  return (
    <div>
      <span className={clusterVersion && h.version && h.version !== clusterVersion ? "font-medium text-amber-700" : ""}>
        {h.version ?? "—"}
      </span>
      {state.includes("fail") && (
        <div>
          <Check severity="error">upgrade {h.upgrade_state}</Check>
        </div>
      )}
      {(level || h.can_rollback) && (
        <div className="text-xs text-amber-700">not committed{level ? ` (feature level ${level})` : ""}</div>
      )}
    </div>
  );
}

function NodeHardware({ h }: { h: HciHost }) {
  if (h.hardware_error) return <span className="text-xs text-amber-700">not read: {h.hardware_error}</span>;
  const bad = badDisks(h.disks);
  const parts: [string, string | null][] = [
    ["node", h.hardware_status],
    ["RAID", h.raid_status],
    ["battery", h.battery_status],
  ];
  return (
    <div className="space-y-0.5 text-xs">
      <div className="flex flex-wrap gap-1">
        {parts
          .filter(([, v]) => v)
          .map(([label, v]) => (
            <span key={label} className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-700">
              {label} {v}
            </span>
          ))}
      </div>
      <div className="text-slate-600">{h.disks.length} disk(s)</div>
      {bad.map((d) => (
        <div key={`${d.slot}-${d.serial_number}`} className="text-red-700">
          slot {d.slot} {d.serial_number}: {d.health ?? d.status}
          {d.life_remaining != null && `, ${d.life_remaining}% life left`}
        </div>
      ))}
    </div>
  );
}

function FederationCard({ f, showOk }: { f: HciOverview["federations"][number]; showOk: boolean }) {
  const areas = areaStatus(f.checks);
  const rows: HciFinding[] = showOk ? f.checks : f.checks.filter((c) => c.severity !== "ok");
  return (
    <section className="space-y-3 rounded-lg bg-white p-4 shadow" aria-label={`Federation ${f.hostname}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="font-medium">
            Federation via <DeviceLink id={f.device_id} name={f.hostname} />{" "}
            <span className="text-xs text-slate-500">{f.management_ip}</span>
          </div>
          <div className="text-xs text-slate-500">
            {f.clusters} cluster(s) · {f.hosts} node(s) · OmniStack {f.versions.join(", ") || "—"} · discovered{" "}
            {formatDate(f.last_discovered_at)}
          </div>
          {f.last_discovery_error && <div className="text-xs text-red-700">{f.last_discovery_error}</div>}
        </div>
        <div className="flex items-center gap-2">
          <StatusBadge status={f.status} />
          <Check severity={f.errors ? "error" : f.warnings ? "warning" : "ok"}>
            {f.errors} error(s) · {f.warnings} warning(s)
          </Check>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2 md:grid-cols-6">
        {HCI_AREAS.map(([area, label]) => (
          <div key={area} className="rounded border p-2 text-sm">
            <div className="text-xs text-slate-500">{label}</div>
            <Check severity={areas[area]} />
          </div>
        ))}
      </div>
      {rows.length > 0 ? (
        <table className="w-full text-left text-sm" aria-label="Checks">
          <thead className="text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <Th>Result</Th>
              <Th>Check</Th>
              <Th>Target</Th>
              <Th>Finding</Th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c, i) => (
              <tr key={`${c.check}-${i}`} className="border-t align-top">
                <td className="py-1.5 pr-3">
                  <Check severity={c.severity} />
                </td>
                <td className="pr-3">{HCI_AREAS.find(([a]) => a === c.area)?.[1] ?? c.area}</td>
                <td className="pr-3">{c.target}</td>
                <td className="pr-3">{c.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="text-sm text-emerald-700">Every check passed.</p>
      )}
    </section>
  );
}

function Hci() {
  const overview = useQuery({ queryKey: ["compute", "hci"], queryFn: () => api.hciOverview() });
  const [federation, setFederation] = useState("");
  const [showOk, setShowOk] = useState(false);
  const o = overview.data;
  if (!o) return null;
  if (o.federations.length === 0) {
    return (
      <p className="rounded-lg bg-white p-4 text-sm text-slate-600 shadow">
        No SimpliVity federation yet. Add any OmniStack Virtual Controller (OVC) as a device of type{" "}
        <code>hypervisor</code> with an API credential the OVC accepts, API platform <code>hpe_simplivity</code> and
        port 443, then run a discovery: one OVC answers for the whole federation.
      </p>
    );
  }
  const mine = <T extends { device_id: number }>(rows: T[]) =>
    federation ? rows.filter((r) => String(r.device_id) === federation) : rows;
  const versionOf = Object.fromEntries(o.clusters.map((c) => [`${c.device_id}:${c.name}`, c.version]));
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-4 text-sm">
        {o.federations.length > 1 && (
          <select
            className="rounded border px-2 py-1"
            aria-label="Federation"
            value={federation}
            onChange={(e) => setFederation(e.target.value)}
          >
            <option value="">all federations</option>
            {o.federations.map((f) => (
              <option key={f.device_id} value={f.device_id}>
                {f.hostname}
              </option>
            ))}
          </select>
        )}
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={showOk} onChange={(e) => setShowOk(e.target.checked)} />
          show passed checks
        </label>
      </div>
      {mine(o.federations).map((f) => (
        <FederationCard key={f.device_id} f={f} showOk={showOk} />
      ))}

      <Table
        label="OmniStack clusters"
        head={["Cluster", "OmniStack", "Nodes", "Arbiter", "Physical capacity", "Efficiency", "Hypervisor"]}
      >
        {mine(o.clusters).map((c) => (
          <tr key={c.id} className="border-t align-top">
            <td className="py-1.5 pr-3">
              <div className="font-medium">{c.name}</div>
              <div className="text-xs text-slate-500">{location([c.federation, c.datacenter])}</div>
            </td>
            <td className="pr-3">
              {c.version ?? "—"}
              {(c.upgrade_state ?? "").toLowerCase().includes("fail") && (
                <div>
                  <Check severity="error">upgrade {c.upgrade_state}</Check>
                </div>
              )}
            </td>
            <td className="pr-3 text-xs">{c.members.join(", ") || "—"}</td>
            <td className="pr-3">
              <Arbiter c={c} />
            </td>
            <td className="min-w-48 pr-3">
              <UsageBar used={c.used_bytes} size={c.allocated_bytes} limit={90} />
              <div className="text-xs text-slate-500">
                {formatCapacity(c.used_bytes)} of {formatCapacity(c.allocated_bytes)}
              </div>
            </td>
            <td className="pr-3 text-xs">
              {c.efficiency_ratio ?? "—"}
              {(c.deduplication_ratio || c.compression_ratio) && (
                <div className="text-slate-500">
                  dedup {c.deduplication_ratio ?? "—"} · compression {c.compression_ratio ?? "—"}
                </div>
              )}
            </td>
            <td className="pr-3 text-xs">{c.hypervisor_type ?? "—"}</td>
          </tr>
        ))}
      </Table>

      <Table
        label="SimpliVity nodes"
        head={["Node", "Cluster", "OmniStack", "Virtual controller", "Hardware", "Hypervisor host"]}
      >
        {mine(o.hosts).map((h) => (
          <tr key={h.id} className="border-t align-top">
            <td className="py-1.5 pr-3">
              <div className="font-medium">{h.name}</div>
              <div className="text-xs text-slate-500">
                {[h.model, h.serial_number && `S/N ${h.serial_number}`].filter(Boolean).join(" · ")}
              </div>
              <div className="text-xs text-slate-500">
                mgmt {h.management_ip ?? "—"} · storage {h.storage_ip ?? "—"} · federation {h.federation_ip ?? "—"}
              </div>
            </td>
            <td className="pr-3">{h.cluster ?? "—"}</td>
            <td className="pr-3">
              <NodeVersion h={h} clusterVersion={versionOf[`${h.device_id}:${h.cluster}`] ?? null} />
            </td>
            <td className="pr-3">
              <div className="text-xs">{h.virtual_controller_name ?? "—"}</div>
              <Check severity={h.state == null ? null : ovcHealthy(h) ? "ok" : "error"}>{h.state}</Check>
            </td>
            <td className="pr-3">
              <NodeHardware h={h} />
            </td>
            <td className="pr-3 text-xs">
              {h.compute_host ?? <span className="text-slate-500">not inventoried</span>}
              {h.hypervisor_management_system_name && (
                <div className="text-slate-500">managed by {h.hypervisor_management_system_name}</div>
              )}
            </td>
          </tr>
        ))}
      </Table>

      <Table label="SimpliVity datastores" head={["Datastore", "Cluster", "Size", "Backup policy", "Replicas"]}>
        {mine(o.datastores).map((d) => (
          <tr key={d.id} className="border-t align-top">
            <td className="py-1.5 pr-3">
              {d.name}
              {d.mount_directory && <div className="text-xs text-slate-500">{d.mount_directory}</div>}
            </td>
            <td className="pr-3">{d.cluster ?? "—"}</td>
            <td className="pr-3">{formatCapacity(d.size_bytes)}</td>
            <td className="pr-3">{d.policy ?? "—"}</td>
            <td className="pr-3">
              {d.single_replica ? <Check severity="warning">single replica</Check> : <Check severity="ok">HA</Check>}
            </td>
          </tr>
        ))}
      </Table>
    </div>
  );
}

// --- page --------------------------------------------------------------------------------

export function ComputePage() {
  const [params, setParams] = useSearchParams();
  const deviceId = params.get("device") ?? "";
  const summary = useQuery({ queryKey: ["compute", "summary"], queryFn: api.computeSummary });
  const hci = useQuery({ queryKey: ["compute", "hci"], queryFn: () => api.hciOverview() });
  const hciOnly = !!summary.data && summary.data.managers.length === 0 && (hci.data?.federations.length ?? 0) > 0;
  const tab = (params.get("tab") as Tab) || (hciOnly ? "hci" : "overview");
  const links = useQuery({
    queryKey: ["compute", "connections", deviceId],
    queryFn: () => api.computeConnections({ device_id: deviceId || undefined }),
    enabled: tab === "connections" || tab === "datastores",
  });
  const setParam = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next);
  };
  const empty = summary.data && hci.data && summary.data.managers.length === 0 && hci.data.federations.length === 0;

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold">Compute</h1>
          <p className="text-sm text-slate-500">
            Hypervisor hosts, virtual machines, datastores and networks as the virtualisation managers report them, how
            the hosts are wired to the network, the SAN and the storage arrays, and the health of HPE SimpliVity
            federations. Read only; refreshed at every discovery of the manager.
          </p>
        </div>
        {tab !== "hci" && summary.data && summary.data.managers.length > 1 && (
          <select
            className="rounded border px-2 py-1 text-sm"
            aria-label="Manager"
            value={deviceId}
            onChange={(e) => setParam("device", e.target.value)}
          >
            <option value="">all managers</option>
            {summary.data.managers.map((m) => (
              <option key={m.device_id} value={m.device_id}>
                {m.hostname}
              </option>
            ))}
          </select>
        )}
      </div>

      {empty ? (
        <p className="rounded-lg bg-white p-4 text-sm text-slate-600 shadow">
          No virtualisation manager yet. Add the vCenter (or a standalone ESXi host) as a device of type{" "}
          <code>hypervisor</code> with an API credential (a read-only vSphere user is enough), API platform{" "}
          <code>vmware_vcenter</code> and port 443; or a Hyper-V host or failover cluster node with API platform{" "}
          <code>microsoft_hyperv</code> and port 5986 (WinRM over HTTPS); or the HPE Morpheus VM Essentials
          manager with API platform <code>hpe_morpheus</code> and port 443. For an HPE SimpliVity federation, add
          any OmniStack Virtual Controller with API platform <code>hpe_simplivity</code> and port 443. Then run a
          discovery.
        </p>
      ) : (
        <>
          <nav className="flex gap-1 border-b text-sm" aria-label="Compute views">
            {TABS.map(([key, label]) => (
              <button
                key={key}
                className={`-mb-px border-b-2 px-3 py-1.5 ${tab === key ? "border-sky-600 font-medium text-sky-700" : "border-transparent text-slate-600"}`}
                aria-current={tab === key ? "page" : undefined}
                onClick={() => {
                  const next = new URLSearchParams(deviceId ? { device: deviceId } : {});
                  next.set("tab", key);
                  setParams(next);
                }}
              >
                {label}
              </button>
            ))}
          </nav>
          {tab === "overview" && <Overview deviceId={deviceId} />}
          {tab === "hosts" && <Hosts deviceId={deviceId} />}
          {tab === "vms" && <Vms key={params.toString()} deviceId={deviceId} params={params} setParam={setParam} />}
          {tab === "datastores" && <Datastores deviceId={deviceId} links={links.data ?? []} />}
          {tab === "networks" && <Networks deviceId={deviceId} />}
          {tab === "connections" && <Connections rows={links.data ?? []} />}
          {tab === "hci" && <Hci />}
        </>
      )}
    </div>
  );
}
