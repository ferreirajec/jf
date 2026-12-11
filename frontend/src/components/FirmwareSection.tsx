import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import { formatDate } from "../utils/format";
import { ComplianceBadge } from "./ComplianceBadge";

export function FirmwareSection({ deviceId }: { deviceId: number }) {
  const firmware = useQuery({ queryKey: ["firmware", deviceId], queryFn: () => api.deviceFirmware(deviceId) });
  if (!firmware.data) return null;
  const { compliance: c, history } = firmware.data;

  return (
    <section className="rounded-lg bg-white p-4 shadow">
      <h2 className="mb-3 font-medium">Firmware</h2>
      <div className="mb-4 flex flex-wrap items-center gap-x-8 gap-y-2 text-sm">
        <div>
          <span className="text-slate-500">Running </span>
          <span className="font-medium">{c.firmware_version ?? "—"}</span>
        </div>
        <ComplianceBadge status={c.status} />
        {c.baseline_name && (
          <div>
            <span className="text-slate-500">Baseline </span>
            <Link to="/firmware" className="text-sky-700 hover:underline">{c.baseline_name}</Link>
          </div>
        )}
        {c.status === "non-compliant" && (
          <div>
            <span className="text-slate-500">Target </span>
            <span className="font-medium">{c.target_version}</span>
          </div>
        )}
        {c.status === "no-baseline" && (
          <Link to="/firmware" className="text-sky-700 hover:underline">Define a baseline for {c.vendor}</Link>
        )}
      </div>
      <h3 className="mb-1 text-sm font-medium text-slate-600">Version history</h3>
      <table className="w-full text-sm">
        <tbody>
          {history.length === 0 && (
            <tr><td className="py-2 text-slate-500">No firmware seen by discovery yet.</td></tr>
          )}
          {history.map((h) => (
            <tr key={h.id} className="border-t">
              <td className="w-56 py-1.5 text-slate-600">{formatDate(h.detected_at)}</td>
              <td className="py-1.5">
                {h.previous_version ? (
                  <>
                    {h.previous_version} <span className="text-slate-400">→</span> <strong>{h.new_version}</strong>
                  </>
                ) : (
                  <>first seen: <strong>{h.new_version}</strong></>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
