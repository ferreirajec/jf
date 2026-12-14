import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { StatusBadge } from "../components/StatusBadge";
import { UsageBar } from "../components/UsageBar";
import { StorageJobForm, type StorageFormMode } from "../components/StorageJobForm";
import { api } from "../services/api";
import type { StorageSystem, StorageSystemDetail } from "../types/api";
import { formatDate } from "../utils/format";
import { canRequestJobs } from "../utils/roles";
import { canProvision, formatCapacity, readinessBadge, storagePlatform, storageTerms } from "../utils/storage";
import { PLATFORM_LABEL } from "../utils/compute";

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

function Card({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="rounded-lg bg-white px-4 py-3 shadow">
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-xl font-semibold">{value}</div>
      {sub && <div className="mt-1 text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

function SystemCard({
  s,
  selected,
  onSelect,
  limit,
}: {
  s: StorageSystem;
  selected: boolean;
  onSelect: () => void;
  limit: number;
}) {
  const ready = s.has_api_credential ? readinessBadge(s.readiness) : null;
  return (
    <button
      onClick={onSelect}
      aria-pressed={selected}
      className={`rounded-lg bg-white p-3 text-left shadow ${selected ? "ring-2 ring-sky-500" : "hover:ring-1 hover:ring-slate-300"}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium">{s.hostname}</span>
        <StatusBadge status={s.status} />
      </div>
      <div className="text-xs text-slate-500">
        {[s.vendor, s.model, s.firmware_version].filter(Boolean).join(" · ") || s.management_ip}
      </div>
      {s.pool_count ? (
        <>
          <div className="mt-2">
            <UsageBar used={s.used_bytes} size={s.size_bytes} limit={limit} />
          </div>
          <div className="mt-1 text-xs text-slate-600">
            {formatCapacity(s.used_bytes)} of {formatCapacity(s.size_bytes)} · {plural(s.volume_count, "volume")} ·{" "}
            {plural(s.lun_count, "LUN")}
          </div>
        </>
      ) : (
        <div className="mt-2 text-xs text-amber-700">
          {s.has_api_credential ? "Not discovered yet" : "No API credential"}
        </div>
      )}
      {ready && (
        <div className="mt-1.5 text-xs">
          <span className="text-slate-500">Upgrade readiness: </span>
          <span title={ready.title} className={`rounded px-1.5 py-0.5 ${ready.style}`}>
            {ready.label}
          </span>
        </div>
      )}
    </button>
  );
}

function SystemDetail({
  system,
  limit,
  canRequest,
}: {
  system: StorageSystemDetail;
  limit: number;
  canRequest: boolean;
}) {
  const [mode, setMode] = useState<StorageFormMode | null>(null);
  const terms = storageTerms(system.api_platform);
  const provision = canProvision(system.api_platform);
  const ontap = storagePlatform(system.api_platform) === "netapp_ontap";
  const [filter, setFilter] = useState("");
  const [showRoot, setShowRoot] = useState(false);
  const volumes = system.volumes.filter(
    (v) =>
      (showRoot || !v.is_svm_root) && (!filter || `${v.svm}/${v.name}`.toLowerCase().includes(filter.toLowerCase())),
  );
  const discovered = system.pool_count > 0;

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between">
        <div>
          <h2 className="text-lg font-semibold">
            <Link to={`/devices/${system.device_id}`} className="text-sky-700 hover:underline">
              {system.hostname}
            </Link>
          </h2>
          <p className="text-sm text-slate-500">
            {system.management_ip} · {PLATFORM_LABEL[storagePlatform(system.api_platform)] ?? system.api_platform} ·
            inventory from {formatDate(system.discovered_at)}
          </p>
        </div>
        {canRequest && provision && discovered && system.has_api_credential && (
          <button
            onClick={() => setMode({ kind: "create" })}
            className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700"
          >
            Provision volume
          </button>
        )}
      </div>

      {!discovered && (
        <p className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          No storage inventory yet. Give the device an API credential and run a discovery from{" "}
          <Link to={`/devices/${system.device_id}`} className="underline">
            its page
          </Link>
          .
        </p>
      )}

      {mode && (
        <StorageJobForm
          key={mode.kind === "create" ? "create" : `${mode.kind}-${mode.volume.id}`}
          system={system}
          mode={mode}
          maxUsage={limit}
          onClose={() => setMode(null)}
        />
      )}

      {discovered && (
        <div className="grid grid-cols-3 gap-4">
          <section className="col-span-2 rounded-lg bg-white p-4 shadow">
            <h3 className="mb-2 font-medium">{terms.pools}</h3>
            <table className="w-full text-sm">
              <thead className="text-left text-slate-500">
                <tr>
                  {["Name", "Node", "Used", "Free", "Size", "State"].map((h) => (
                    <th key={h} className="py-1 font-medium">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {system.pools.map((p) => (
                  <tr key={p.name} className="border-t">
                    <td className="py-1.5 font-medium">{p.name}</td>
                    <td className="py-1.5 text-slate-600">{p.node ?? "—"}</td>
                    <td className="w-48 py-1.5">
                      <UsageBar used={p.used_bytes} size={p.size_bytes} limit={limit} />
                    </td>
                    <td className="py-1.5">{formatCapacity(p.available_bytes)}</td>
                    <td className="py-1.5">{formatCapacity(p.size_bytes)}</td>
                    <td className="py-1.5">{p.state ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {provision && (
              <p className="mt-2 text-xs text-slate-500">
                The line marks the {limit}% limit: provisioning that would go past it is refused.
              </p>
            )}
          </section>
          <section className="rounded-lg bg-white p-4 shadow">
            <h3 className="mb-2 font-medium">{terms.svms}</h3>
            <ul className="space-y-1 text-sm">
              {system.svms.map((s) => (
                <li key={s.name} className="flex flex-wrap justify-between gap-x-2">
                  <span className={s.state === "running" ? "" : "text-slate-400"}>
                    {s.name}
                    {s.state !== "running" && <span className="ml-1 text-xs">({s.state})</span>}
                  </span>
                  <span className="text-xs uppercase text-slate-500">{s.protocols.join(" ") || "—"}</span>
                  {!ontap && (s.interfaces ?? []).length > 0 && (
                    <span className="basis-full text-xs text-slate-500">
                      {(s.interfaces ?? []).filter((i) => i.kind === "fc").length} FC ·{" "}
                      {(s.interfaces ?? []).filter((i) => i.kind === "ip").length} iSCSI target port(s)
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </section>
        </div>
      )}

      {discovered && (
        <section className="rounded-lg bg-white p-4 shadow">
          <div className="mb-2 flex items-center justify-between gap-3">
            <h3 className="font-medium">Volumes ({volumes.length})</h3>
            <div className="flex items-center gap-3 text-sm">
              {ontap && (
                <label className="flex items-center gap-1 text-slate-600">
                  <input type="checkbox" checked={showRoot} onChange={(e) => setShowRoot(e.target.checked)} />
                  SVM root volumes
                </label>
              )}
              <input
                placeholder={`Filter ${terms.svm.toLowerCase()}/volume`}
                aria-label="Filter volumes"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                className="rounded border px-2 py-1"
              />
            </div>
          </div>
          <table className="w-full text-sm">
            <thead className="text-left text-slate-500">
              <tr>
                {["Volume", terms.pool, "Used", "Size", "Access", ""].map((h) => (
                  <th key={h} className="py-1 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {volumes.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-3 text-slate-500">
                    No volumes.
                  </td>
                </tr>
              )}
              {volumes.map((v) => (
                <tr key={v.id} className="border-t">
                  <td className="py-1.5">
                    <span className="text-slate-500">{v.svm}/</span>
                    <span className="font-medium">{v.name}</span>
                    {v.state && v.state !== "online" && (
                      <span className="ml-1 text-xs text-amber-700">({v.state})</span>
                    )}
                  </td>
                  <td className="py-1.5 text-slate-600">{v.pool ?? "—"}</td>
                  <td className="w-44 py-1.5">
                    <UsageBar used={v.used_bytes} size={v.size_bytes} limit={limit} />
                  </td>
                  <td className="py-1.5">{formatCapacity(v.size_bytes)}</td>
                  <td className="py-1.5 text-xs text-slate-600">
                    {v.nas_path && (
                      <div className="font-mono">
                        NFS {v.nas_path} ({v.export_policy})
                      </div>
                    )}
                    {v.lun_count > 0 && <div>{v.lun_count} LUN(s)</div>}
                    {!v.nas_path && !v.lun_count && "—"}
                  </td>
                  <td className="py-1.5 text-right">
                    {v.busy_job_id ? (
                      <Link to={`/jobs/${v.busy_job_id}`} className="text-xs text-amber-700 hover:underline">
                        in job {v.busy_job_id}
                      </Link>
                    ) : (
                      canRequest &&
                      provision &&
                      !v.is_svm_root && (
                        <span className="space-x-3">
                          <button
                            onClick={() => setMode({ kind: "resize", volume: v })}
                            className="text-sky-700 hover:underline"
                          >
                            Resize
                          </button>
                          <button
                            onClick={() => setMode({ kind: "delete", volume: v })}
                            className="text-red-700 hover:underline"
                          >
                            Delete
                          </button>
                        </span>
                      )
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {system.luns.length > 0 && (
        <section className="rounded-lg bg-white p-4 shadow">
          <h3 className="mb-2 font-medium">LUNs ({system.luns.length})</h3>
          <table className="w-full text-sm">
            <thead className="text-left text-slate-500">
              <tr>
                {[ontap ? "Path" : "Volume", terms.svm, "Size", ontap ? "OS" : "SCSI id", terms.igroups, "State"].map(
                  (h) => (
                    <th key={h} className="py-1 font-medium">
                      {h}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {system.luns.map((l) => (
                <tr key={`${l.svm}${l.name}`} className="border-t">
                  <td className="py-1.5 font-mono text-xs">{l.name}</td>
                  <td className="py-1.5">{l.svm}</td>
                  <td className="py-1.5">{formatCapacity(l.size_bytes)}</td>
                  <td className={ontap ? "py-1.5" : "py-1.5 font-mono text-xs"}>
                    {(ontap ? l.os_type : l.naa) ?? "—"}
                  </td>
                  <td className="py-1.5">
                    {l.igroups.join(", ") || <span className="text-amber-700">not mapped</span>}
                  </td>
                  <td className="py-1.5">{l.state ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}

export function StoragePage() {
  const [search, setSearch] = useSearchParams();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const summary = useQuery({ queryKey: ["storage", "summary"], queryFn: api.storageSummary });
  const systems = summary.data?.systems ?? [];
  const selectedId = Number(search.get("system")) || systems[0]?.device_id;
  const detail = useQuery({
    queryKey: ["storage", "system", selectedId],
    queryFn: () => api.storageSystem(selectedId!),
    enabled: !!selectedId,
  });
  const limit = summary.data?.max_pool_usage_percent ?? 90;
  const s = summary.data;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">Storage</h1>
        <p className="text-sm text-slate-500">
          Capacity, volumes and LUNs of the storage arrays, read through their API at each discovery. Creating, resizing
          or deleting a volume is a job: an engineer other than the requester approves it, and a dry run checks it
          first.
        </p>
      </div>

      {summary.error && (
        <p role="alert" className="text-red-600">
          {summary.error.message}
        </p>
      )}

      {s && (
        <div className="grid grid-cols-5 gap-3">
          <Card
            label="Physical capacity"
            value={formatCapacity(s.size_bytes)}
            sub={<UsageBar used={s.used_bytes} size={s.size_bytes} limit={limit} />}
          />
          <Card label="Free" value={formatCapacity(s.available_bytes)} sub={`${formatCapacity(s.used_bytes)} used`} />
          <Card
            label="Provisioned"
            value={formatCapacity(s.provisioned_bytes)}
            sub={
              s.size_bytes ? `${Math.round((s.provisioned_bytes / s.size_bytes) * 100)}% of the capacity` : undefined
            }
          />
          <Card
            label="Volumes / LUNs"
            value={`${s.volume_count} / ${s.lun_count}`}
            sub={`${systems.length} ${systems.length === 1 ? "array" : "arrays"}`}
          />
          <Card
            label="Active storage jobs"
            value={s.active_jobs}
            sub={
              <Link to="/jobs" className="text-sky-700 hover:underline">
                Jobs →
              </Link>
            }
          />
        </div>
      )}

      {s && systems.length === 0 && (
        <p className="rounded-lg bg-white p-6 text-center text-slate-500 shadow">
          No storage arrays yet. Add an{" "}
          <Link to="/credentials" className="text-sky-700 underline">
            API credential
          </Link>
          , then a device of type storage that uses it.
        </p>
      )}

      {systems.length > 0 && (
        <div className="grid grid-cols-3 gap-3" aria-label="Storage arrays">
          {systems.map((sys) => (
            <SystemCard
              key={sys.device_id}
              s={sys}
              limit={limit}
              selected={sys.device_id === selectedId}
              onSelect={() => setSearch({ system: String(sys.device_id) })}
            />
          ))}
        </div>
      )}

      {detail.error && (
        <p role="alert" className="text-red-600">
          {detail.error.message}
        </p>
      )}
      {detail.data && <SystemDetail system={detail.data} limit={limit} canRequest={canRequestJobs(me.data?.role)} />}
    </div>
  );
}
