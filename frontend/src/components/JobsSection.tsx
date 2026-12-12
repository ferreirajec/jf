import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import { formatDate } from "../utils/format";
import { JobStatusBadge } from "./JobStatusBadge";

/** Upgrades and pre-checks that included this device. */
export function JobsSection({ deviceId }: { deviceId: number }) {
  const jobs = useQuery({ queryKey: ["jobs", "device", deviceId], queryFn: () => api.deviceJobs(deviceId) });
  if (!jobs.data?.length) return null;
  return (
    <section className="rounded-lg bg-white p-4 shadow">
      <h2 className="mb-3 font-medium">Jobs</h2>
      <table className="w-full text-sm">
        <thead className="text-left text-slate-500">
          <tr>
            {["Job", "Result", "Versions", "Message", "Finished"].map((h) => (
              <th key={h} className="py-1 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {jobs.data.map((j) => (
            <tr key={j.job_id} className="border-t">
              <td className="py-1.5">
                <Link to={`/jobs/${j.job_id}`} className="text-sky-700 hover:underline">{j.job_name}</Link>
              </td>
              <td className="py-1.5"><JobStatusBadge status={j.status} /></td>
              <td className="py-1.5">
                {j.version_before ?? "—"}
                {j.version_after && j.version_after !== j.version_before && <> → {j.version_after}</>}
              </td>
              <td className="py-1.5 text-slate-600">{j.message ?? ""}</td>
              <td className="py-1.5 text-slate-600">{formatDate(j.finished_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
