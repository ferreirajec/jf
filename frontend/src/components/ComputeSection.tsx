import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../services/api";

/** On a virtualisation manager's page: what its last discovery found. */
export function ComputeSection({ deviceId }: { deviceId: number }) {
  const summary = useQuery({ queryKey: ["compute", "summary"], queryFn: api.computeSummary });
  const m = summary.data?.managers.find((x) => x.device_id === deviceId);
  const link = (tab: string) => `/compute?device=${deviceId}&tab=${tab}`;
  return (
    <section className="rounded-lg bg-white p-4 shadow" aria-label="Compute inventory">
      <div className="mb-3 flex items-baseline justify-between">
        <h2 className="font-medium">Compute inventory</h2>
        <Link to={link("overview")} className="text-sm text-sky-700 hover:underline">
          Open in Compute →
        </Link>
      </div>
      {!m || m.hosts + m.vms === 0 ? (
        <p className="text-sm text-slate-500">Nothing yet: run a discovery with an API credential.</p>
      ) : (
        <dl className="grid grid-cols-4 gap-4 text-sm">
          {[
            ["Clusters", m.clusters, "overview"],
            ["Hosts", m.hosts, "hosts"],
            ["Virtual machines", `${m.vms} (${m.vms_on} on)`, "vms"],
            ["Connections", "view", "connections"],
          ].map(([label, value, tab]) => (
            <div key={label}>
              <dt className="text-xs uppercase tracking-wide text-slate-500">{label}</dt>
              <dd className="text-lg font-semibold">
                <Link to={link(tab as string)} className="hover:underline">
                  {value}
                </Link>
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}
