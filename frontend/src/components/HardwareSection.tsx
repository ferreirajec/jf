import { useQuery } from "@tanstack/react-query";
import { api } from "../services/api";
import type { InventoryItem } from "../types/api";

const LABELS: Record<string, [string, string]> = {
  chassis: ["chassis", "chassis"],
  stack: ["stack member", "stack members"],
  module: ["module", "modules"],
  cpu: ["CPU", "CPUs"],
  "power-supply": ["power supply", "power supplies"],
  fan: ["fan", "fans"],
  transceiver: ["transceiver", "transceivers"],
};

export function summarize(items: InventoryItem[]): string {
  const counts = new Map<string, number>();
  for (const i of items) counts.set(i.category, (counts.get(i.category) ?? 0) + 1);
  return [...counts]
    .map(([cat, n]) => `${n} ${(LABELS[cat] ?? [cat, cat])[n === 1 ? 0 : 1]}`)
    .join(" · ");
}

export function HardwareSection({ deviceId }: { deviceId: number }) {
  const inventory = useQuery({ queryKey: ["inventory", deviceId], queryFn: () => api.inventory(deviceId) });
  const items = inventory.data ?? [];

  return (
    <section className="rounded-lg bg-white p-4 shadow">
      <div className="mb-3 flex items-baseline justify-between">
        <h2 className="font-medium">Hardware</h2>
        {items.length > 0 && <span className="text-sm text-slate-500">{summarize(items)}</span>}
      </div>
      {inventory.error && <p role="alert" className="text-sm text-red-600">{inventory.error.message}</p>}
      <table className="w-full text-sm">
        <thead className="text-left text-slate-500">
          <tr>
            {["Component", "Name", "Model", "Serial number", "Port", "HW rev", "Manufacturer", "FRU"].map((h) => (
              <th key={h} className="py-1 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.length === 0 && !inventory.isLoading && (
            <tr><td colSpan={8} className="py-3 text-slate-500">No hardware inventory yet. Run a discovery.</td></tr>
          )}
          {items.map((i) => (
            <tr key={i.id} className="border-t">
              <td className="py-1.5">{(LABELS[i.category] ?? [i.category])[0]}</td>
              <td className="py-1.5" title={i.description ?? undefined}>{i.name ?? i.description ?? "—"}</td>
              <td className="py-1.5">{i.model ?? "—"}</td>
              <td className="py-1.5 font-mono">{i.serial_number ?? "—"}</td>
              <td className="py-1.5 font-mono">{i.port ?? ""}</td>
              <td className="py-1.5">{i.hardware_rev ?? ""}</td>
              <td className="py-1.5">{i.manufacturer ?? ""}</td>
              <td className="py-1.5">{i.is_fru == null ? "" : i.is_fru ? "yes" : "no"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
