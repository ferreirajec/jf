import { useQuery } from "@tanstack/react-query";
import { api } from "../services/api";
import type { HealthSensor } from "../types/api";
import { formatDate } from "../utils/format";
import { HealthBadge } from "./HealthBadge";

const KIND_LABELS: Record<string, string> = {
  temperature: "Temperature",
  fan: "Fan",
  "power-supply": "Power supply",
  voltage: "Voltage",
  current: "Current",
  power: "Power",
  other: "Other",
};

export function formatReading(s: Pick<HealthSensor, "value" | "unit">): string {
  if (s.value == null) return "—";
  const value = Number.isInteger(s.value) ? s.value.toString() : s.value.toFixed(1);
  return s.unit ? `${value} ${s.unit}` : value;
}

export function formatThresholds(s: Pick<HealthSensor, "threshold_warning" | "threshold_critical" | "unit">): string {
  const parts = [];
  if (s.threshold_warning != null) parts.push(`warn ${s.threshold_warning}`);
  if (s.threshold_critical != null) parts.push(`crit ${s.threshold_critical}`);
  return parts.join(" · ");
}

export function HealthSection({ deviceId }: { deviceId: number }) {
  const health = useQuery({ queryKey: ["health", deviceId], queryFn: () => api.deviceHealth(deviceId) });
  const data = health.data;
  const sensors = data?.sensors ?? [];
  const problems = sensors.filter((s) => s.status === "warning" || s.status === "critical").length;

  return (
    <section className="rounded-lg bg-white p-4 shadow">
      <div className="mb-3 flex items-baseline justify-between">
        <h2 className="flex items-center gap-2 font-medium">
          Health {data && <HealthBadge status={data.status} />}
        </h2>
        {data?.checked_at && (
          <span className="text-sm text-slate-500">
            {sensors.length} readings{problems ? ` · ${problems} need attention` : ""} · {formatDate(data.checked_at)}
          </span>
        )}
      </div>
      {health.error && <p role="alert" className="text-sm text-red-600">{health.error.message}</p>}
      <table className="w-full text-sm">
        <thead className="text-left text-slate-500">
          <tr>
            {["Status", "Type", "Sensor", "Reading", "Thresholds", "Source"].map((h) => (
              <th key={h} className="py-1 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sensors.length === 0 && !health.isLoading && (
            <tr>
              <td colSpan={6} className="py-3 text-slate-500">
                No health readings. They are read over SNMP (ENTITY-SENSOR-MIB, CISCO-ENVMON-MIB) at each discovery.
              </td>
            </tr>
          )}
          {sensors.map((s) => (
            <tr key={s.id} className="border-t">
              <td className="py-1.5"><HealthBadge status={s.status} /></td>
              <td className="py-1.5">{KIND_LABELS[s.kind] ?? s.kind}</td>
              <td className="py-1.5">{s.name}</td>
              <td className="py-1.5 font-mono">{formatReading(s)}</td>
              <td className="py-1.5 text-slate-500">{formatThresholds(s)}</td>
              <td className="py-1.5 text-slate-500">{s.source}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
