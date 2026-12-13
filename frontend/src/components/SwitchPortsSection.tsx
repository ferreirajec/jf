import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../services/api";
import { vlanText } from "../utils/datacenter";
import { filterPorts, modeSummary, portVlans } from "../utils/switchports";

/** An Ethernet switch's ports with their VLAN configuration (read over SSH), what is plugged
 * into each, and where the hosts' VLANs disagree with the port; then its MAC address table. */
export function SwitchPortsSection({ deviceId }: { deviceId: number }) {
  const ports = useQuery({ queryKey: ["switchports", deviceId], queryFn: () => api.switchports(deviceId) });
  const [q, setQ] = useState("");
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [showMacs, setShowMacs] = useState(false);
  const rows = ports.data ?? [];
  if (rows.length === 0) return null;
  const issues = rows.filter((p) => p.issues.length > 0).length;
  const shown = filterPorts(rows, q, onlyIssues);
  return (
    <section className="rounded-lg bg-white p-4 shadow" aria-label="Switch ports">
      <div className="mb-3 flex flex-wrap items-baseline gap-3">
        <h2 className="font-medium">Switch ports</h2>
        <span className="text-sm text-slate-500">{modeSummary(rows)}</span>
        {issues > 0 && (
          <span className="rounded bg-fuchsia-100 px-1.5 py-0.5 text-xs text-fuchsia-800">
            {issues} VLAN mismatch{issues > 1 ? "es" : ""} with the hosts
          </span>
        )}
        <span className="ml-auto flex items-center gap-3 text-sm">
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} />
            Only mismatches
          </label>
          <input
            className="w-56 rounded border px-2 py-1"
            placeholder="Port, host, VLAN"
            aria-label="Search switch ports"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </span>
      </div>
      <div className="max-h-[28rem] overflow-auto">
        <table className="w-full text-sm">
          <thead className="sticky top-0 bg-white text-left text-slate-500">
            <tr>
              {["Port", "Mode / VLANs", "Plugged in", "Host VLANs", "MACs", "Check"].map((h) => (
                <th key={h} className="py-1 pr-3 font-medium">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((p) => (
              <tr key={p.name} className={`border-t align-top ${p.issues.length ? "bg-fuchsia-50" : ""}`}>
                <td className="py-1.5 pr-3 font-mono">{p.name}</td>
                <td className="py-1.5 pr-3 font-mono text-xs">
                  {portVlans(p) || "—"}
                  {p.voice_vlan != null && <span className="block text-slate-500">voice {p.voice_vlan}</span>}
                </td>
                <td className="py-1.5 pr-3 text-xs">
                  {p.hosts.map((h) => (
                    <span key={h} className="block">
                      {h}
                    </span>
                  ))}
                  {p.neighbor && !p.hosts.length && <span className="block text-slate-600">{p.neighbor}</span>}
                  {!p.neighbor && !p.hosts.length && <span className="text-slate-400">—</span>}
                </td>
                <td className="py-1.5 pr-3 text-xs">{vlanText(p.host_vlans, 6) || "—"}</td>
                <td className="py-1.5 pr-3 text-xs">{p.mac_count || "—"}</td>
                <td className="py-1.5 pr-3 text-xs">
                  {p.issues.length > 0 ? (
                    p.issues.map((i) => (
                      <span key={i} className="block text-fuchsia-800">
                        {i}
                      </span>
                    ))
                  ) : p.hosts.length > 0 ? (
                    <span className="text-emerald-700">VLANs agree</span>
                  ) : (
                    <span className="text-slate-400">—</span>
                  )}
                </td>
              </tr>
            ))}
            {shown.length === 0 && (
              <tr>
                <td colSpan={6} className="py-3 text-slate-500">
                  No port matches.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <button className="mt-3 text-sm text-sky-700 hover:underline" onClick={() => setShowMacs((v) => !v)}>
        {showMacs ? "Hide" : "Show"} the MAC address table
      </button>
      {showMacs && <MacTable deviceId={deviceId} />}
    </section>
  );
}

function MacTable({ deviceId }: { deviceId: number }) {
  const macs = useQuery({ queryKey: ["mac-table", deviceId], queryFn: () => api.macTable(deviceId) });
  const [q, setQ] = useState("");
  const query = q.trim().toLowerCase();
  const rows = (macs.data ?? []).filter(
    (m) => !query || [m.mac, m.port, String(m.vlan ?? "")].some((v) => v.toLowerCase().includes(query)),
  );
  return (
    <div className="mt-2">
      <input
        className="mb-2 w-56 rounded border px-2 py-1 text-sm"
        placeholder="MAC, port, VLAN"
        aria-label="Search MAC table"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      <div className="max-h-72 overflow-auto">
        <table className="w-full text-sm" aria-label="MAC address table">
          <thead className="sticky top-0 bg-white text-left text-slate-500">
            <tr>
              {["MAC", "VLAN", "Port", "Type"].map((h) => (
                <th key={h} className="py-1 pr-3 font-medium">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((m) => (
              <tr key={`${m.mac}|${m.vlan}|${m.port}`} className="border-t">
                <td className="py-1 pr-3 font-mono text-xs">{m.mac}</td>
                <td className="py-1 pr-3 text-xs">{m.vlan ?? "—"}</td>
                <td className="py-1 pr-3 font-mono text-xs">{m.port}</td>
                <td className="py-1 pr-3 text-xs text-slate-500">{m.static ? "static" : "dynamic"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
