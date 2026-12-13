import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import { CHECK_STYLE, HCI_AREAS, areaStatus } from "../utils/compute";

/** On a SimpliVity federation's page (the device is one of its OVCs): the checks in short. */
export function HciSection({ deviceId }: { deviceId: number }) {
  const overview = useQuery({ queryKey: ["compute", "hci", deviceId], queryFn: () => api.hciOverview(String(deviceId)) });
  const f = overview.data?.federations[0];
  const areas = f && areaStatus(f.checks);
  return (
    <section className="rounded-lg bg-white p-4 shadow" aria-label="SimpliVity federation">
      <div className="mb-3 flex items-baseline justify-between">
        <h2 className="font-medium">SimpliVity federation</h2>
        <Link to="/compute?tab=hci" className="text-sm text-sky-700 hover:underline">
          Open in Compute →
        </Link>
      </div>
      {!f || f.hosts === 0 ? (
        <p className="text-sm text-slate-500">Nothing yet: run a discovery with an API credential the OVC accepts.</p>
      ) : (
        <div className="space-y-3 text-sm">
          <p>
            {f.clusters} cluster(s) · {f.hosts} node(s) · OmniStack {f.versions.join(", ")} ·{" "}
            <span className={f.errors ? "font-medium text-red-700" : f.warnings ? "text-amber-700" : "text-emerald-700"}>
              {f.errors} error(s), {f.warnings} warning(s)
            </span>
          </p>
          <div className="grid grid-cols-3 gap-2 md:grid-cols-6">
            {HCI_AREAS.map(([area, label]) => {
              const s = areas?.[area];
              return (
                <div key={area} className="rounded border p-2">
                  <div className="text-xs text-slate-500">{label}</div>
                  <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${s ? CHECK_STYLE[s] : "bg-slate-100 text-slate-500"}`}>
                    {s ?? "—"}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
