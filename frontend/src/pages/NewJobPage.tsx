import { useMutation, useQuery } from "@tanstack/react-query";
import { FormEvent, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { Field, inputClass } from "../components/Field";
import { api } from "../services/api";
import type { FirmwareImage } from "../types/api";
import { API_UPGRADE_PLATFORMS, formatBytes, localInputToIso } from "../utils/jobs";

/** The image a compliance row points to: same vendor as the device and the target version. */
function imageFor(images: FirmwareImage[], vendor: string | undefined, version: string | null): FirmwareImage | undefined {
  if (!version) return undefined;
  return images.find(
    (i) => i.version.toLowerCase() === version.toLowerCase() && (!vendor || i.vendor.toLowerCase() === vendor.toLowerCase()),
  );
}

export function NewJobPage() {
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const presetDevice = Number(search.get("device")) || null;
  const presetVersion = search.get("version");

  const images = useQuery({ queryKey: ["firmware", "images"], queryFn: api.listImages });
  const presetDeviceInfo = useQuery({
    queryKey: ["device", presetDevice],
    queryFn: () => api.getDevice(presetDevice!),
    enabled: !!presetDevice,
  });
  const [imageId, setImageId] = useState<number | null>(Number(search.get("image")) || null);
  const [selected, setSelected] = useState<Set<number>>(new Set(presetDevice ? [presetDevice] : []));
  const [dryRun, setDryRun] = useState(false);
  const [reload, setReload] = useState(true);
  const [name, setName] = useState("");
  const [startAt, setStartAt] = useState("");
  const [windowEnd, setWindowEnd] = useState("");
  const [concurrency, setConcurrency] = useState(1);
  const [maxFailures, setMaxFailures] = useState(1);
  const [vrf, setVrf] = useState("");
  const [comment, setComment] = useState("");

  // Coming from the compliance table: pick the image of the target version.
  useEffect(() => {
    if (imageId || !images.data || !presetVersion) return;
    const match = imageFor(images.data, presetDeviceInfo.data?.vendor, presetVersion);
    if (match) setImageId(match.id);
  }, [imageId, images.data, presetVersion, presetDeviceInfo.data]);

  const image = images.data?.find((i) => i.id === imageId);
  const devices = useQuery({
    queryKey: ["firmware", "images", imageId, "devices"],
    queryFn: () => api.imageDevices(imageId!),
    enabled: !!imageId,
  });
  const eligible = useMemo(() => new Set(devices.data?.filter((d) => d.eligible).map((d) => d.device_id)), [devices.data]);
  const chosen = [...selected].filter((id) => eligible.has(id));

  const create = useMutation({
    mutationFn: api.createUpgradeJob,
    onSuccess: (job) => navigate(`/jobs/${job.id}`),
  });

  function toggle(id: number) {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelected(next);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!imageId) return;
    create.mutate({
      image_id: imageId,
      device_ids: chosen,
      name: name.trim() || null,
      dry_run: dryRun,
      reload,
      concurrency,
      max_failures: maxFailures,
      scheduled_at: localInputToIso(startAt),
      window_end: localInputToIso(windowEnd),
      copy_vrf: vrf.trim() || null,
      comment: comment.trim() || null,
    });
  }

  const missingPreset = presetVersion && images.data && !image && !imageId;

  return (
    <form onSubmit={onSubmit} className="space-y-6">
      <div>
        <Link to="/jobs" className="text-sm text-sky-700 hover:underline">← Jobs</Link>
        <h1 className="text-xl font-semibold">New firmware upgrade</h1>
        <p className="text-sm text-slate-500">
          {image?.platform === "netapp_ontap"
            ? "Each cluster is updated through the ONTAP REST API: pre-checks with the storage health checks (HA, takeover and giveback, aggregates, LIFs, SAN paths through both nodes, disks…; any error stops the job), package download, ONTAP's update checks, then an automated non-disruptive update node by node (takeover and giveback), and the version and health checks again."
            : image?.platform === "hpe_nimble"
              ? "Each group is updated through the NimbleOS REST API: pre-checks with the storage health checks (controllers active and standby, data and FC ports on both, host logins, alarms…; any error stops the job), the version offered by HPE InfoSight, package download by the array, NimbleOS's update checks, then the non-disruptive update one controller at a time, and the version and health checks again."
              : "Each device is upgraded over SSH: pre-checks, copy and MD5 check, boot image, reload, and a check of the version it comes back with."}{" "}
          Devices are upgraded {concurrency === 1 ? "one at a time" : `${concurrency} at a time`}.
        </p>
      </div>

      <section className="space-y-3 rounded-lg bg-white p-4 shadow">
        <h2 className="font-medium">1. Image</h2>
        {missingPreset && (
          <p className="text-sm text-amber-700">
            There is no image for version {presetVersion} yet. <Link to="/firmware" className="underline">Add it on the Firmware page</Link>.
          </p>
        )}
        <select
          aria-label="Image"
          className={inputClass}
          value={imageId ?? ""}
          onChange={(e) => setImageId(Number(e.target.value) || null)}
          required
        >
          <option value="">Choose an image…</option>
          {images.data?.map((i) => (
            <option key={i.id} value={i.id}>
              {i.vendor} {i.version} · {i.platform} · {i.filename}
            </option>
          ))}
        </select>
        {image && (
          <p className="text-sm text-slate-600">
            {formatBytes(image.size_bytes)} · {image.md5 ? `MD5 ${image.md5}` : "no MD5 (the copy will not be verified)"} ·{" "}
            {image.source_url ?? "must already be on the devices"}
          </p>
        )}
      </section>

      {image && (
        <section className="rounded-lg bg-white p-4 shadow">
          <div className="mb-2 flex items-baseline justify-between">
            <h2 className="font-medium">2. Devices</h2>
            <span className="text-sm text-slate-500">{chosen.length} selected</span>
          </div>
          <table className="w-full text-sm">
            <thead className="text-left text-slate-500">
              <tr>
                {["", "Device", "Model", "Site", "Running", "Note"].map((h) => (
                  <th key={h} className="py-1 font-medium">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {devices.data?.length === 0 && (
                <tr><td colSpan={6} className="py-3 text-slate-500">No {image.vendor} devices in the inventory.</td></tr>
              )}
              {devices.data?.map((d) => (
                <tr key={d.device_id} className={`border-t ${d.eligible ? "" : "text-slate-400"}`}>
                  <td className="py-1.5">
                    <input
                      type="checkbox"
                      aria-label={`Select ${d.hostname}`}
                      disabled={!d.eligible}
                      checked={d.eligible && selected.has(d.device_id)}
                      onChange={() => toggle(d.device_id)}
                    />
                  </td>
                  <td className="py-1.5">{d.hostname}</td>
                  <td className="py-1.5">{d.model ?? "—"}</td>
                  <td className="py-1.5">{d.site ?? "—"}</td>
                  <td className="py-1.5">{d.firmware_version ?? "—"}</td>
                  <td className="py-1.5">
                    {d.reason ?? (d.up_to_date ? <span className="text-emerald-700">already on {image.version}</span> : "")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {image && (
        <section className="space-y-4 rounded-lg bg-white p-4 shadow">
          <h2 className="font-medium">3. Options</h2>
          <div className="flex flex-wrap gap-6 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
              Dry run (pre-checks only, no approval needed)
            </label>
            <label className={`flex items-center gap-2 ${dryRun ? "text-slate-400" : ""}`}>
              <input type="checkbox" checked={reload} disabled={dryRun} onChange={(e) => setReload(e.target.checked)} />
              {API_UPGRADE_PLATFORMS.includes(image.platform)
                ? "Start the update (off: download the package and run the checks only)"
                : "Reload to activate (off: copy and set the boot image only)"}
            </label>
          </div>
          <div className="grid grid-cols-4 gap-3">
            <Field label="Start" hint="Empty: as soon as approved">
              <input type="datetime-local" className={inputClass} value={startAt} onChange={(e) => setStartAt(e.target.value)} />
            </Field>
            <Field label="Window ends" hint="Devices not started by then are skipped">
              <input type="datetime-local" className={inputClass} value={windowEnd} onChange={(e) => setWindowEnd(e.target.value)} />
            </Field>
            <Field label="Devices at a time">
              <input type="number" min={1} max={20} className={inputClass} value={concurrency} onChange={(e) => setConcurrency(Number(e.target.value))} />
            </Field>
            <Field label="Stop after failures" hint="0: never stop">
              <input type="number" min={0} max={500} className={inputClass} value={maxFailures} onChange={(e) => setMaxFailures(Number(e.target.value))} />
            </Field>
          </div>
          <div className="grid grid-cols-4 gap-3">
            <Field label="Name" hint="Optional">
              <input className={inputClass} value={name} onChange={(e) => setName(e.target.value)} placeholder={`Upgrade to ${image.vendor} ${image.version}`} />
            </Field>
            {image.platform === "cisco_nxos" ? (
              <Field label="Copy VRF" hint="NX-OS: VRF to reach the file server, e.g. management">
                <input className={inputClass} value={vrf} onChange={(e) => setVrf(e.target.value)} />
              </Field>
            ) : (
              <div />
            )}
            <div className="col-span-2">
              <Field label="Comment for the approver" hint="Change ticket, reason…">
                <input className={inputClass} value={comment} onChange={(e) => setComment(e.target.value)} />
              </Field>
            </div>
          </div>
        </section>
      )}

      <div className="flex items-center justify-end gap-3">
        {create.error && <p role="alert" className="text-sm text-red-600">{create.error.message}</p>}
        <button
          disabled={!image || chosen.length === 0 || create.isPending}
          className="rounded bg-emerald-700 px-4 py-1.5 text-sm text-white hover:bg-emerald-600 disabled:opacity-50"
        >
          {dryRun ? "Run pre-checks" : "Request approval"}
        </button>
      </div>
    </form>
  );
}
