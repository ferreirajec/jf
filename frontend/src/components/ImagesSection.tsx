import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import { UPGRADE_PLATFORMS, type FirmwareImage, type FirmwareImageInput, type UpgradePlatform } from "../types/api";
import { formatBytes } from "../utils/jobs";
import { Field, inputClass } from "./Field";

interface FormState {
  vendor: string;
  platform: UpgradePlatform;
  model_pattern: string;
  version: string;
  filename: string;
  source_url: string;
  size_bytes: string;
  md5: string;
  notes: string;
}

const EMPTY: FormState = {
  vendor: "",
  platform: "cisco_ios",
  model_pattern: "",
  version: "",
  filename: "",
  source_url: "",
  size_bytes: "",
  md5: "",
  notes: "",
};

const PLATFORM_LABELS: Record<UpgradePlatform, string> = {
  cisco_ios: "Cisco IOS / IOS-XE (bundle)",
  cisco_xe: "Cisco IOS-XE (bundle)",
  cisco_nxos: "Cisco NX-OS",
  arista_eos: "Arista EOS",
  netapp_ontap: "NetApp ONTAP (REST API)",
  hpe_nimble: "HPE Alletra 5000/6000, Nimble (REST API)",
};

function toInput(f: FormState): FirmwareImageInput {
  return {
    vendor: f.vendor.trim(),
    platform: f.platform,
    model_pattern: f.model_pattern.trim() || null,
    version: f.version.trim(),
    filename: f.filename.trim(),
    source_url: f.source_url.trim() || null,
    size_bytes: f.size_bytes.trim() ? Number(f.size_bytes) : null,
    md5: f.md5.trim() || null,
    notes: f.notes.trim() || null,
  };
}

function fromImage(i: FirmwareImage): FormState {
  return {
    vendor: i.vendor,
    platform: i.platform,
    model_pattern: i.model_pattern ?? "",
    version: i.version,
    filename: i.filename,
    source_url: i.source_url ?? "",
    size_bytes: i.size_bytes?.toString() ?? "",
    md5: i.md5 ?? "",
    notes: i.notes ?? "",
  };
}

export function ImagesSection({ canManage, canPlan }: { canManage: boolean; canPlan: boolean }) {
  const qc = useQueryClient();
  const [form, setForm] = useState<FormState>(EMPTY);
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const images = useQuery({ queryKey: ["firmware", "images"], queryFn: api.listImages });

  const done = () => {
    setEditing(null);
    setForm(EMPTY);
    qc.invalidateQueries({ queryKey: ["firmware", "images"] });
  };
  const save = useMutation({
    mutationFn: (f: FormState) =>
      editing === "new" || editing === null ? api.createImage(toInput(f)) : api.updateImage(editing, toInput(f)),
    onSuccess: done,
  });
  const remove = useMutation({ mutationFn: api.deleteImage, onSuccess: done });
  const ontap = form.platform === "netapp_ontap";
  const nimble = form.platform === "hpe_nimble";
  const set = (key: keyof FormState) => (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    save.mutate(form);
  }

  return (
    <section className="rounded-lg bg-white p-4 shadow">
      <div className="mb-3 flex items-center justify-between">
        <div>
          <h2 className="font-medium">Images</h2>
          <p className="text-sm text-slate-500">
            Firmware files the devices copy from your file server during an upgrade. The version must be written as
            discovery reports it, so the upgrade can confirm it afterwards.
          </p>
        </div>
        {canManage && (
          <button
            onClick={() => {
              setForm(EMPTY);
              setEditing(editing === "new" ? null : "new");
            }}
            className="shrink-0 rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700"
          >
            {editing === "new" ? "Cancel" : "Add image"}
          </button>
        )}
      </div>

      {editing !== null && (
        <form onSubmit={onSubmit} className="mb-4 space-y-3 rounded border border-slate-200 bg-slate-50 p-4">
          <div className="grid grid-cols-4 gap-3">
            <Field label="Vendor" hint="As shown on the device, e.g. Cisco">
              <input className={inputClass} value={form.vendor} onChange={set("vendor")} required />
            </Field>
            <Field label="Platform">
              <select className={inputClass} value={form.platform} onChange={set("platform")}>
                {UPGRADE_PLATFORMS.map((p) => (
                  <option key={p} value={p}>{PLATFORM_LABELS[p]}</option>
                ))}
              </select>
            </Field>
            <Field label="Version" hint={ontap ? "As ONTAP reports it, e.g. 9.15.1 or 9.14.1P6" : nimble ? "As NimbleOS reports it, e.g. 6.1.2.300" : "e.g. 17.12.4, 10.3(5), 4.32.2F"}>
              <input className={inputClass} value={form.version} onChange={set("version")} required />
            </Field>
            <Field label="Model pattern" hint="Optional, e.g. C9300-*">
              <input className={inputClass} value={form.model_pattern} onChange={set("model_pattern")} />
            </Field>
          </div>
          <div className="grid grid-cols-4 gap-3">
            <Field label="File name" hint={ontap ? "The package, e.g. 9151_q_image.tgz" : nimble ? "A label only, e.g. NOS-6.1.2.300" : "Name on the device flash"}>
              <input className={inputClass} value={form.filename} onChange={set("filename")} required />
            </Field>
            <div className="col-span-2">
              <Field
                label="Source URL"
                hint={
                  ontap
                    ? "http or https URL the cluster downloads the package from. Empty if already on the cluster."
                    : nimble
                    ? "Not used: the array downloads the package from HPE InfoSight"
                    : "http, https, ftp, sftp, tftp or scp. Empty if already on the devices."
                }
              >
                <input
                  className={inputClass}
                  value={form.source_url}
                  onChange={set("source_url")}
                  disabled={nimble}
                  placeholder={
                    ontap
                      ? "http://files.example.net/ontap/9151_q_image.tgz"
                      : nimble
                        ? ""
                        : "http://files.example.net/ios/cat9k_iosxe.17.12.04.SPA.bin"
                  }
                />
              </Field>
            </div>
            <Field label="Size (bytes)" hint="Optional; checked against free space">
              <input className={inputClass} value={form.size_bytes} onChange={set("size_bytes")} inputMode="numeric" pattern="\d*" />
            </Field>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <Field
              label="MD5"
              hint={ontap ? "Not used: ONTAP verifies the package signature" : nimble ? "Not used: NimbleOS verifies the package" : "Optional but recommended: the copy is verified against it"}
            >
              <input className={`${inputClass} font-mono`} value={form.md5} onChange={set("md5")} disabled={ontap || nimble} />
            </Field>
            <Field label="Notes">
              <input className={inputClass} value={form.notes} onChange={set("notes")} />
            </Field>
          </div>
          {nimble && (
            <p className="text-xs text-slate-500">
              The array downloads the version from HPE InfoSight (it must be offered to the group). HPE Alletra MP /
              9000, Primera and 3PAR have no update call in their API: they are updated through the Service Processor /
              SSMC or DSCC; check them before and after with Upgrade readiness on the Storage page.
            </p>
          )}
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
              Save image
            </button>
          </div>
        </form>
      )}

      {remove.error && <p role="alert" className="text-sm text-red-600">{remove.error.message}</p>}
      <table className="w-full text-sm">
        <thead className="text-left text-slate-500">
          <tr>
            {["Version", "Platform", "File", "Size", "MD5", ""].map((h) => (
              <th key={h} className="py-1 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {images.data?.length === 0 && (
            <tr><td colSpan={6} className="py-3 text-slate-500">No images yet.</td></tr>
          )}
          {images.data?.map((i) => (
            <tr key={i.id} className="border-t align-top">
              <td className="py-1.5">
                <span className="font-medium">{i.vendor} {i.version}</span>
                {i.model_pattern && <span className="font-mono text-slate-500"> {i.model_pattern}</span>}
              </td>
              <td className="py-1.5">{PLATFORM_LABELS[i.platform]}</td>
              <td className="py-1.5">
                <div className="font-mono">{i.filename}</div>
                {i.source_url && <div className="max-w-xs truncate text-xs text-slate-500" title={i.source_url}>{i.source_url}</div>}
              </td>
              <td className="py-1.5">{formatBytes(i.size_bytes)}</td>
              <td className="py-1.5 font-mono text-xs">{i.md5 ? `${i.md5.slice(0, 8)}…` : "—"}</td>
              <td className="space-x-3 whitespace-nowrap py-1.5 text-right">
                {canPlan && (
                  <Link to={`/jobs/new?image=${i.id}`} className="font-medium text-emerald-700 hover:underline">
                    Plan upgrade
                  </Link>
                )}
                {canManage && (
                  <>
                    <button
                      onClick={() => {
                        setForm(fromImage(i));
                        setEditing(i.id);
                      }}
                      className="text-sky-700 hover:underline"
                    >
                      Edit
                    </button>
                    <button
                      onClick={() => confirm(`Delete image ${i.filename}?`) && remove.mutate(i.id)}
                      className="text-red-700 hover:underline"
                    >
                      Delete
                    </button>
                  </>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
