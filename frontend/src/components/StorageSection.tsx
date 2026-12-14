import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import { canRequestJobs } from "../utils/roles";
import { canProvision, formatCapacity, storageTerms } from "../utils/storage";
import { ReadinessPanel } from "./ReadinessPanel";
import { UsageBar } from "./UsageBar";

/** Capacity of a storage array, with a link to its volumes on the Storage page. */
export function StorageSection({ deviceId }: { deviceId: number }) {
  const system = useQuery({
    queryKey: ["storage", "system", deviceId],
    queryFn: () => api.storageSystem(deviceId),
    retry: false,
  });
  const summary = useQuery({ queryKey: ["storage", "summary"], queryFn: api.storageSummary });
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const s = system.data;
  if (!s) return null;
  const limit = summary.data?.max_pool_usage_percent ?? 90;
  return (
    <section className="rounded-lg bg-white p-4 shadow">
      <div className="mb-3 flex items-baseline justify-between">
        <h2 className="font-medium">Storage</h2>
        <Link to={`/storage?system=${deviceId}`} className="text-sm text-sky-700 hover:underline">
          {canProvision(s.api_platform) ? "Volumes and provisioning →" : "Volumes and LUNs →"}
        </Link>
      </div>
      {s.pool_count === 0 ? (
        <p className="text-sm text-slate-500">No storage inventory yet: run a discovery with the API credential.</p>
      ) : (
        <>
          <dl className="mb-3 grid grid-cols-5 gap-4 text-sm">
            {[
              ["Capacity", formatCapacity(s.size_bytes)],
              ["Free", formatCapacity(s.available_bytes)],
              ["Provisioned", formatCapacity(s.provisioned_bytes)],
              [storageTerms(s.api_platform).pools, s.pool_count],
              ["Volumes / LUNs", `${s.volume_count} / ${s.lun_count}`],
            ].map(([label, value]) => (
              <div key={label}>
                <dt className="text-xs uppercase tracking-wide text-slate-500">{label}</dt>
                <dd className="mt-0.5">{value}</dd>
              </div>
            ))}
          </dl>
          <table className="w-full text-sm">
            <tbody>
              {s.pools.map((p) => (
                <tr key={p.name} className="border-t">
                  <td className="w-40 py-1.5 font-medium">{p.name}</td>
                  <td className="w-40 py-1.5 text-slate-600">{p.node}</td>
                  <td className="py-1.5">
                    <UsageBar used={p.used_bytes} size={p.size_bytes} limit={limit} />
                  </td>
                  <td className="w-40 py-1.5 text-right text-slate-600">
                    {formatCapacity(p.available_bytes)} free of {formatCapacity(p.size_bytes)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {canProvision(s.api_platform) && s.has_api_credential && canRequestJobs(me.data?.role) && (
        <ReadinessPanel deviceId={deviceId} platform={s.api_platform} />
      )}
    </section>
  );
}
