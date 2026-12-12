import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import { canRequestJobs } from "../utils/roles";
import { AlertTable } from "./AlertTable";

/** The device's active alerts; nothing when it has none. */
export function DeviceAlerts({ deviceId }: { deviceId: number }) {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const alerts = useQuery({
    queryKey: ["alerts", "device", deviceId],
    queryFn: () => api.listAlerts({ status: "active", deviceId }),
  });
  if (!alerts.data?.items.length) return null;
  return (
    <section className="rounded-lg border border-amber-200 bg-white p-4 shadow">
      <div className="mb-2 flex items-baseline justify-between">
        <h2 className="font-medium">Active alerts ({alerts.data.total})</h2>
        <Link to="/alerts" className="text-sm text-sky-700 hover:underline">
          All alerts →
        </Link>
      </div>
      <AlertTable alerts={alerts.data.items} canAct={canRequestJobs(me.data?.role)} showDevice={false} />
    </section>
  );
}
