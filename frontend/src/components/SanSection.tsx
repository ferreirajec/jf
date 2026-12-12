import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import type { SanLogin, SanPort, SanZone } from "../types/api";
import { formatDate } from "../utils/format";
import { KIND_STYLE, formatCount, portErrors, portRole } from "../utils/san";

type Tab = "ports" | "logins" | "zones";

export function KindBadge({ kind }: { kind: SanLogin["kind"] }) {
  return <span className={`rounded px-1.5 py-0.5 text-xs ${KIND_STYLE[kind]}`}>{kind}</span>;
}

function PortState({ p }: { p: SanPort }) {
  const color = p.online ? "text-emerald-700" : p.detail?.includes("Disabled") ? "text-slate-400" : "text-slate-500";
  return (
    <span className={color} title={p.detail ?? undefined}>
      {p.state}
      {p.detail && !p.online && <span className="ml-1 text-xs text-slate-400">({p.detail})</span>}
    </span>
  );
}

/** Ports, logged-in devices and active zoning of a Fibre Channel switch. */
export function SanSection({ deviceId }: { deviceId: number }) {
  const [tab, setTab] = useState<Tab>("ports");
  const [onlyUsed, setOnlyUsed] = useState(false);
  const detail = useQuery({
    queryKey: ["san", "switch", deviceId],
    queryFn: () => api.sanSwitch(deviceId),
    retry: false,
  });
  const d = detail.data;
  if (!d) return null;
  const sw = d.switch;
  const ports = onlyUsed ? d.ports.filter((p) => p.online) : d.ports;
  const loginOn = new Map(d.logins.map((l) => [l.port, l]));
  return (
    <section className="rounded-lg bg-white p-4 shadow" aria-label="Fibre Channel">
      <div className="mb-3 flex items-baseline justify-between">
        <h2 className="font-medium">Fibre Channel</h2>
        <Link to="/san" className="text-sm text-sky-700 hover:underline">
          Fabrics and redundancy →
        </Link>
      </div>
      <dl className="mb-3 grid grid-cols-6 gap-4 text-sm">
        {[
          ["Fabric", sw.fabrics.join(", ") || "—"],
          ["Domain", sw.domain_id ?? "—"],
          ["Switch WWN", <span className="font-mono text-xs">{sw.switch_wwn ?? "—"}</span>],
          ["Ports online", `${sw.ports_online} / ${sw.ports_total}`],
          ["Active zoneset", sw.zoneset ?? "—"],
          ["Read", formatDate(sw.discovered_at)],
        ].map(([label, value]) => (
          <div key={label as string}>
            <dt className="text-xs uppercase tracking-wide text-slate-500">{label}</dt>
            <dd className="mt-0.5">{value}</dd>
          </div>
        ))}
      </dl>
      <div className="mb-2 flex items-center justify-between">
        <div className="flex gap-1" role="tablist">
          {(
            [
              ["ports", `Ports (${d.ports.length})`],
              ["logins", `Logged in (${d.logins.length})`],
              ["zones", `Zones (${d.zones.length})`],
            ] as [Tab, string][]
          ).map(([key, label]) => (
            <button
              key={key}
              role="tab"
              aria-selected={tab === key}
              onClick={() => setTab(key)}
              className={`rounded px-3 py-1 text-sm ${tab === key ? "bg-slate-900 text-white" : "hover:bg-slate-100"}`}
            >
              {label}
            </button>
          ))}
        </div>
        {tab === "ports" && (
          <label className="text-sm text-slate-600">
            <input type="checkbox" className="mr-1" checked={onlyUsed} onChange={(e) => setOnlyUsed(e.target.checked)} />
            online only
          </label>
        )}
      </div>

      {tab === "ports" && (
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="py-1">Port</th>
              <th>State</th>
              <th>Type</th>
              <th>Speed</th>
              <th>VSAN</th>
              <th>Connected to</th>
              <th className="text-right" title="CRC errors">CRC</th>
              <th className="text-right" title="Link failures">Link fail</th>
              <th className="text-right" title="Loss of sync / loss of signal">Sync / signal</th>
            </tr>
          </thead>
          <tbody>
            {ports.map((p) => {
              const login = loginOn.get(p.name);
              const errors = portErrors(p) > 0;
              return (
                <tr key={p.name} className={`border-t ${errors ? "bg-amber-50" : ""}`}>
                  <td className="py-1 font-mono">{p.name}</td>
                  <td>
                    <PortState p={p} />
                  </td>
                  <td>
                    {p.port_type}
                    {portRole(p.port_type) && <span className="ml-1 text-xs text-slate-400">{portRole(p.port_type)}</span>}
                  </td>
                  <td>{p.speed ?? "—"}</td>
                  <td>{p.vsan ?? "—"}</td>
                  <td className="text-slate-600">
                    {[p.neighbor ?? (login ? login.alias ?? login.wwpn : null), p.port_channel]
                      .filter(Boolean)
                      .join(" · ")}
                  </td>
                  <td className={`text-right ${(p.crc_errors ?? 0) > 0 ? "font-medium text-amber-800" : ""}`}>
                    {formatCount(p.crc_errors)}
                  </td>
                  <td className={`text-right ${(p.link_failures ?? 0) > 0 ? "font-medium text-amber-800" : ""}`}>
                    {formatCount(p.link_failures)}
                  </td>
                  <td className="text-right">
                    {formatCount(p.sync_losses)} / {formatCount(p.signal_losses)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      {tab === "logins" && <LoginTable logins={d.logins} showSwitch={false} />}

      {tab === "zones" &&
        (d.zones.length === 0 ? (
          <p className="text-sm text-slate-500">No active zoning.</p>
        ) : (
          <ZoneList zones={d.zones} logins={d.logins} />
        ))}
    </section>
  );
}

export function LoginTable({ logins, showSwitch }: { logins: SanLogin[]; showSwitch: boolean }) {
  if (logins.length === 0) return <p className="text-sm text-slate-500">No device logged in.</p>;
  return (
    <table className="w-full text-sm">
      <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
        <tr>
          {showSwitch && <th className="py-1">Switch</th>}
          <th className="py-1">Port</th>
          <th>WWPN</th>
          <th>Alias</th>
          <th>Kind</th>
          <th>Vendor</th>
          <th>Fabric</th>
          <th>Zones</th>
        </tr>
      </thead>
      <tbody>
        {logins.map((l) => (
          <tr key={`${l.device_id}-${l.wwpn}-${l.vsan}`} className="border-t">
            {showSwitch && (
              <td className="py-1">
                <Link to={`/devices/${l.device_id}`} className="text-sky-700 hover:underline">
                  {l.hostname}
                </Link>
              </td>
            )}
            <td className="py-1 font-mono">{l.port ?? "—"}</td>
            <td className="font-mono text-xs" title={l.wwnn ? `node ${l.wwnn}` : undefined}>
              {l.wwpn}
            </td>
            <td>{l.alias ?? <span className="text-slate-400">—</span>}</td>
            <td>
              <KindBadge kind={l.kind} />
            </td>
            <td className="text-slate-600" title={l.symbolic ?? undefined}>
              {l.vendor ?? "—"}
            </td>
            <td className="text-slate-600">{l.fabric_name ?? "—"}</td>
            <td className={l.zones.length ? "text-slate-600" : "text-amber-700"}>
              {l.zones.length ? l.zones.join(", ") : "not zoned"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ZoneList({ zones, logins }: { zones: SanZone[]; logins: SanLogin[] }) {
  const byWwpn = new Map(logins.map((l) => [l.wwpn, l]));
  return (
    <ul className="space-y-2 text-sm">
      {zones.map((z) => (
        <li key={`${z.zoneset}-${z.vsan}-${z.name}`} className="rounded border border-slate-200 p-2">
          <div className="font-medium">
            {z.name}
            <span className="ml-2 text-xs font-normal text-slate-500">
              {z.zoneset}
              {z.vsan != null && ` · VSAN ${z.vsan}`}
            </span>
          </div>
          <ul className="mt-1 flex flex-wrap gap-1">
            {z.members.map((m) => {
              const login = byWwpn.get(m);
              return (
                <li
                  key={m}
                  className={`rounded px-1.5 py-0.5 font-mono text-xs ${login ? "bg-slate-100" : "bg-amber-50 text-amber-800"}`}
                  title={login ? `logged in on port ${login.port}` : "not logged in to this switch"}
                >
                  {login?.alias ? `${login.alias} ` : ""}
                  <span className="text-slate-500">{m}</span>
                </li>
              );
            })}
          </ul>
        </li>
      ))}
    </ul>
  );
}
