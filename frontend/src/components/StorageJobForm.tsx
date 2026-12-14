import { useMutation } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../services/api";
import type { StorageProtocol, StorageSystemDetail, StorageVolume } from "../types/api";
import { localInputToIso } from "../utils/jobs";
import { formatCapacity, splitList, storageRules, storageTerms, usagePercent, volumeNameError } from "../utils/storage";
import { Field, inputClass } from "./Field";

const GIB = 1024 ** 3;
const OS_TYPES = ["linux", "windows", "vmware", "hyper_v", "aix", "solaris", "xen", "hpux"];
/** The protocol names of a request, as the inventory lists them on an SVM / system. */
const SVM_PROTOCOL: Record<StorageProtocol, string> = { nfs: "nfs", iscsi: "iscsi", fc: "fcp", none: "none" };

export type StorageFormMode = { kind: "create" } | { kind: "resize" | "delete"; volume: StorageVolume };

interface Props {
  system: StorageSystemDetail;
  mode: StorageFormMode;
  maxUsage: number;
  onClose: () => void;
}

/** Request a create, resize or delete of a volume. The job opens once created: it waits for an approver unless
 * it is a dry run (pre-checks only). */
export function StorageJobForm({ system, mode, maxUsage, onClose }: Props) {
  const navigate = useNavigate();
  const volume = mode.kind === "create" ? null : mode.volume;
  const rules = storageRules(system.api_platform);
  const terms = storageTerms(system.api_platform);
  const runningSvms = system.svms.filter((s) => s.state === "running" || s.state == null);
  const [svm, setSvm] = useState(volume?.svm ?? runningSvms[0]?.name ?? "");
  const [name, setName] = useState(volume?.name ?? "");
  const [pool, setPool] = useState(system.pools.find((p) => p.state === "online")?.name ?? "");
  const [sizeGib, setSizeGib] = useState(volume?.size_bytes ? String(Math.round(volume.size_bytes / GIB)) : "100");
  const svmProtocols = system.svms.find((s) => s.name === svm)?.protocols ?? [];
  const protocols = rules.protocols.filter((p) => p === "none" || svmProtocols.includes(SVM_PROTOCOL[p]));
  const [protocol, setProtocol] = useState<StorageProtocol>(protocols[0]);
  const [clients, setClients] = useState("");
  const [initiators, setInitiators] = useState("");
  const [osType, setOsType] = useState("linux");
  const [lunGib, setLunGib] = useState("");
  const [dryRun, setDryRun] = useState(false);
  const [startAt, setStartAt] = useState("");
  const [windowEnd, setWindowEnd] = useState("");
  const [comment, setComment] = useState("");
  const [confirmName, setConfirmName] = useState("");

  const create = useMutation({
    mutationFn: api.createStorageJob,
    onSuccess: (job) => navigate(`/jobs/${job.id}`),
  });

  const effectiveProtocol = protocols.includes(protocol) ? protocol : protocols[0];
  const size = Number(sizeGib);
  const nameError = mode.kind === "create" && name ? volumeNameError(name, system.api_platform) : null;
  const chosenPool = system.pools.find((p) => p.name === pool);
  // Thin volumes take no space now: the limit applies to the pool as it is. CPGs share the
  // system's free space: there the limit applies to the system, as the job checks it.
  const usageOf = rules.sharedFreeSpace ? system : chosenPool;
  const usageName = rules.sharedFreeSpace ? "the system" : pool;
  const poolAfter =
    mode.kind === "create" && chosenPool && usageOf && size > 0
      ? usagePercent((usageOf.used_bytes ?? 0) + (rules.thin ? 0 : size * GIB), usageOf.size_bytes)
      : null;
  const currentGib = volume?.size_bytes ? volume.size_bytes / GIB : 0;
  const shrinkRefused = mode.kind === "resize" && !rules.canShrink && size > 0 && size < currentGib;
  const block = effectiveProtocol === "iscsi" || effectiveProtocol === "fc";

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const common = {
      device_id: system.device_id,
      svm,
      name,
      dry_run: dryRun,
      scheduled_at: localInputToIso(startAt),
      window_end: localInputToIso(windowEnd),
      comment: comment.trim() || null,
    };
    if (mode.kind === "create") {
      create.mutate({
        ...common,
        operation: "create-volume",
        pool,
        size_gib: size,
        protocol: effectiveProtocol,
        nfs_clients: effectiveProtocol === "nfs" ? splitList(clients) : [],
        initiators: block ? splitList(initiators) : [],
        os_type: osType,
        lun_size_gib: effectiveProtocol === "iscsi" && rules.separateLun && lunGib ? Number(lunGib) : null,
      });
    } else if (mode.kind === "resize") {
      create.mutate({ ...common, operation: "resize-volume", size_gib: size });
    } else {
      create.mutate({ ...common, operation: "delete-volume" });
    }
  }

  const title =
    mode.kind === "create"
      ? `Provision a volume on ${system.hostname}`
      : mode.kind === "resize"
        ? `Resize ${volume!.svm}/${volume!.name}`
        : `Delete ${volume!.svm}/${volume!.name}`;
  const deleteBlocked = mode.kind === "delete" && !dryRun && confirmName !== volume!.name;

  return (
    <form
      onSubmit={onSubmit}
      className="space-y-4 rounded-lg border-2 border-sky-200 bg-white p-4 shadow"
      aria-label={title}
    >
      <div className="flex items-baseline justify-between">
        <h2 className="font-medium">{title}</h2>
        <button type="button" onClick={onClose} className="text-sm text-slate-500 hover:underline">
          Close
        </button>
      </div>

      {mode.kind === "create" && (
        <>
          <div className="grid grid-cols-4 gap-3">
            <Field label={terms.svm}>
              <select className={inputClass} value={svm} onChange={(e) => setSvm(e.target.value)} required>
                {runningSvms.map((s) => (
                  <option key={s.name} value={s.name}>
                    {s.name} ({s.protocols.join(", ") || "no protocols"})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Volume name" hint={nameError ?? `${rules.nameHint}, up to ${rules.maxName}`}>
              <input
                className={`${inputClass} ${nameError ? "border-red-400" : ""}`}
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
                maxLength={rules.maxName}
              />
            </Field>
            <Field label={terms.pool}>
              <select className={inputClass} value={pool} onChange={(e) => setPool(e.target.value)} required>
                {system.pools.map((p) => (
                  <option key={p.name} value={p.name} disabled={p.state !== "online"}>
                    {p.name} — {formatCapacity(p.available_bytes)} free
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label="Size (GiB)"
              hint={
                poolAfter == null
                  ? undefined
                  : rules.thin
                    ? `thin: ${usageName} is ${poolAfter}% used now (limit ${maxUsage}%)`
                    : `${usageName} would be ${poolAfter}% used (limit ${maxUsage}%)`
              }
            >
              <input
                type="number"
                min={1}
                step="any"
                className={`${inputClass} ${poolAfter != null && poolAfter > maxUsage ? "border-red-400" : ""}`}
                value={sizeGib}
                onChange={(e) => setSizeGib(e.target.value)}
                required
              />
            </Field>
          </div>
          <fieldset className="text-sm">
            <legend className="mb-1">Access</legend>
            <div className="flex gap-4">
              {protocols.map((p) => (
                <label key={p} className="flex items-center gap-1">
                  <input
                    type="radio"
                    name="protocol"
                    checked={effectiveProtocol === p}
                    onChange={() => setProtocol(p)}
                  />
                  {p === "nfs"
                    ? "NFS export"
                    : p === "iscsi"
                      ? rules.separateLun
                        ? "iSCSI LUN"
                        : "iSCSI"
                      : p === "fc"
                        ? "Fibre Channel"
                        : "none (volume only)"}
                </label>
              ))}
            </div>
          </fieldset>
          {effectiveProtocol === "nfs" && (
            <Field
              label="NFS clients"
              hint="IP addresses or networks allowed to mount it, separated by commas or lines"
            >
              <textarea
                className={`${inputClass} h-16 font-mono text-xs`}
                value={clients}
                onChange={(e) => setClients(e.target.value)}
                placeholder="10.20.0.0/24, 10.20.1.15"
                required
              />
            </Field>
          )}
          {block && (
            <div className="grid grid-cols-4 gap-3">
              <div className="col-span-2">
                <Field
                  label={effectiveProtocol === "fc" ? "Initiators (WWPN)" : "Initiators (IQN)"}
                  hint={rules.accessHint}
                >
                  <textarea
                    className={`${inputClass} h-16 font-mono text-xs`}
                    value={initiators}
                    onChange={(e) => setInitiators(e.target.value)}
                    placeholder={effectiveProtocol === "fc" ? "21:00:f4:e9:d4:a1:b2:c3" : "iqn.1994-05.com.redhat:db01"}
                    required
                  />
                </Field>
              </div>
            </div>
          )}
          {effectiveProtocol === "iscsi" && rules.separateLun && (
            <div className="grid grid-cols-4 gap-3">
              <Field label="Host OS">
                <select className={inputClass} value={osType} onChange={(e) => setOsType(e.target.value)}>
                  {OS_TYPES.map((o) => (
                    <option key={o}>{o}</option>
                  ))}
                </select>
              </Field>
              <Field label="LUN size (GiB)" hint="Default: 90% of the volume">
                <input
                  type="number"
                  min={1}
                  step="any"
                  className={inputClass}
                  value={lunGib}
                  onChange={(e) => setLunGib(e.target.value)}
                  placeholder={size > 0 ? String(Math.floor(size * 0.9)) : ""}
                />
              </Field>
            </div>
          )}
        </>
      )}

      {mode.kind === "resize" && (
        <div className="grid grid-cols-4 gap-3">
          <Field label="Current size">
            <p className="py-1">
              {formatCapacity(volume!.size_bytes)} ({formatCapacity(volume!.used_bytes)} used)
            </p>
          </Field>
          <Field
            label="New size (GiB)"
            hint={
              shrinkRefused
                ? "This array's volumes can grow, not shrink"
                : rules.canShrink
                  ? "Cannot go below the used space"
                  : "Volumes on this array can only grow"
            }
          >
            <input
              type="number"
              min={rules.canShrink ? 1 : Math.ceil(currentGib)}
              step="any"
              className={inputClass}
              value={sizeGib}
              onChange={(e) => setSizeGib(e.target.value)}
              required
            />
          </Field>
        </div>
      )}

      {mode.kind === "delete" && (
        <div className="space-y-2 text-sm">
          <p className="rounded bg-red-50 p-2 text-red-800">
            {rules.separateLun
              ? `The volume, its ${volume!.lun_count} LUN(s) and their data are destroyed once the job runs. The export policy and igroup this application created for it are removed when nothing else uses them.`
              : "The volume and its data are destroyed once the job runs: the hosts lose access first. A volume with snapshots is refused. The initiator group or host this application created for it is removed when nothing else uses it."}
          </p>
          {!dryRun && (
            <Field label={`Type ${volume!.name} to confirm`}>
              <input className={inputClass} value={confirmName} onChange={(e) => setConfirmName(e.target.value)} />
            </Field>
          )}
        </div>
      )}

      <div className="grid grid-cols-4 gap-3">
        <Field label="Start" hint="Empty: as soon as approved">
          <input
            type="datetime-local"
            className={inputClass}
            value={startAt}
            onChange={(e) => setStartAt(e.target.value)}
          />
        </Field>
        <Field label="Window ends" hint="Not started by then: skipped">
          <input
            type="datetime-local"
            className={inputClass}
            value={windowEnd}
            onChange={(e) => setWindowEnd(e.target.value)}
          />
        </Field>
        <div className="col-span-2">
          <Field label="Comment / change ticket">
            <input
              className={inputClass}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              maxLength={2000}
            />
          </Field>
        </div>
      </div>

      <div className="flex items-center justify-between gap-3">
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
          Dry run: only the pre-checks, no approval needed
        </label>
        <div className="flex items-center gap-3">
          {create.error && (
            <p role="alert" className="text-sm text-red-600">
              {create.error.message}
            </p>
          )}
          <button
            disabled={create.isPending || !!nameError || deleteBlocked || shrinkRefused}
            className={`rounded px-3 py-1 text-sm text-white disabled:opacity-50 ${
              mode.kind === "delete" && !dryRun ? "bg-red-700 hover:bg-red-600" : "bg-emerald-700 hover:bg-emerald-600"
            }`}
          >
            {dryRun ? "Run pre-checks" : "Request approval"}
          </button>
        </div>
      </div>
    </form>
  );
}
