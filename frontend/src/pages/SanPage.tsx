import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { LoginTable } from "../components/SanSection";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../services/api";
import type { SanFabric, SanRedundancyGroup } from "../types/api";
import { formatDate } from "../utils/format";

function FabricCard({ f }: { f: SanFabric }) {
  return (
    <div className="rounded-lg bg-white p-4 shadow">
      <div className="flex items-baseline justify-between gap-2">
        <span className="font-medium">{f.name}</span>
        <span className="text-xs text-slate-500">{f.zoneset ?? "no zoning"}</span>
      </div>
      <div className="mt-1 font-mono text-xs text-slate-400">{f.key.startsWith("device:") ? "" : f.key}</div>
      <dl className="mt-3 grid grid-cols-3 gap-2 text-sm">
        {[
          ["Initiators", f.initiators],
          ["Targets", f.targets],
          ["Ports online", `${f.ports_online} / ${f.ports_total}`],
        ].map(([label, value]) => (
          <div key={label as string}>
            <dt className="text-xs uppercase tracking-wide text-slate-500">{label}</dt>
            <dd className="text-lg font-semibold">{value}</dd>
          </div>
        ))}
      </dl>
      <ul className="mt-3 space-y-1 text-sm">
        {f.switches.map((s) => (
          <li key={s.device_id} className="flex justify-between gap-2">
            <Link to={`/devices/${s.device_id}`} className="text-sky-700 hover:underline">
              {s.hostname}
            </Link>
            <span className="text-xs text-slate-500">
              {[s.model, s.firmware_version, s.domain_id != null && `domain ${s.domain_id}`, s.principal && "principal"]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function RedundancyRow({ g }: { g: SanRedundancyGroup }) {
  const ok = g.status === "ok";
  return (
    <tr className={`border-t ${ok ? "" : "bg-amber-50"}`}>
      <td className="py-1.5 font-medium">{g.name}</td>
      <td className="text-slate-600">{g.kind}</td>
      <td>{g.fabrics.join(", ")}</td>
      <td className="font-mono text-xs text-slate-500">{g.wwpns.join(" ")}</td>
      <td>
        <span
          className={`rounded px-1.5 py-0.5 text-xs ${ok ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-800"}`}
        >
          {ok ? "both fabrics" : "single fabric"}
        </span>
      </td>
    </tr>
  );
}

export function SanPage() {
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const fabrics = useQuery({ queryKey: ["san", "fabrics"], queryFn: api.sanFabrics });
  const switches = useQuery({ queryKey: ["san", "switches"], queryFn: api.sanSwitches });
  const redundancy = useQuery({ queryKey: ["san", "redundancy"], queryFn: api.sanRedundancy });
  const found = useQuery({
    queryKey: ["san", "logins", search],
    queryFn: () => api.sanLogins({ q: search }),
    enabled: search.length > 0,
  });
  const problems = redundancy.data?.groups.filter((g) => g.status !== "ok").length ?? 0;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">SAN</h1>
        <p className="text-sm text-slate-500">
          Fibre Channel fabrics as the Brocade (Fabric OS) and Cisco MDS (NX-OS, SAN-OS) switches report them over SSH:
          ports, devices logged in, active zoning, and whether every host and storage array reaches two fabrics. Read only;
          refreshed at every discovery of the switches.
        </p>
      </div>

      {switches.data && switches.data.length === 0 && (
        <p className="rounded-lg bg-white p-4 text-sm text-slate-600 shadow">
          No FC switch discovered yet. Add the switches as devices with an SSH credential (platform <code>brocade_fos</code>{" "}
          or <code>cisco_mds</code>, or leave it empty to detect it) and run a discovery.
        </p>
      )}

      {fabrics.data && fabrics.data.length > 0 && (
        <div className="grid grid-cols-2 gap-4 xl:grid-cols-3">
          {fabrics.data.map((f) => (
            <FabricCard key={f.key} f={f} />
          ))}
        </div>
      )}

      {redundancy.data && redundancy.data.groups.length > 0 && (
        <section className="rounded-lg bg-white p-4 shadow" aria-label="Fabric redundancy">
          <div className="mb-2 flex items-baseline justify-between">
            <h2 className="font-medium">Fabric redundancy</h2>
            <span className={`text-sm ${problems ? "text-amber-700" : "text-emerald-700"}`}>
              {redundancy.data.fabrics < 2
                ? "only one fabric known: discover the switches of the other fabric"
                : problems
                  ? `${problems} in a single fabric`
                  : "every host and array reaches two fabrics"}
            </span>
          </div>
          <p className="mb-2 text-xs text-slate-500">
            Hosts are grouped by the host name their HBA driver registers (HN:) or by the alias without its port suffix
            (esx01_hba0, esx01_hba1 → esx01); arrays by their node WWN.
          </p>
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="py-1">Name</th>
                <th>Kind</th>
                <th>Fabrics</th>
                <th>WWPNs</th>
                <th>Redundancy</th>
              </tr>
            </thead>
            <tbody>
              {redundancy.data.groups.map((g) => (
                <RedundancyRow key={`${g.kind}-${g.name}`} g={g} />
              ))}
            </tbody>
          </table>
          {redundancy.data.ungrouped.length > 0 && (
            <p className="mt-2 text-xs text-slate-500">
              {redundancy.data.ungrouped.length} initiator(s) without alias or host name: {redundancy.data.ungrouped.join(", ")}
            </p>
          )}
        </section>
      )}

      {switches.data && switches.data.length > 0 && (
        <section className="rounded-lg bg-white p-4 shadow">
          <h2 className="mb-2 font-medium">Switches</h2>
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="py-1">Switch</th>
                <th>Status</th>
                <th>Model</th>
                <th>Firmware</th>
                <th>Fabric</th>
                <th className="text-right">Ports online</th>
                <th className="text-right">Ports with errors</th>
                <th className="text-right">Logins</th>
                <th className="text-right">Zones</th>
                <th>Read</th>
              </tr>
            </thead>
            <tbody>
              {switches.data.map((s) => (
                <tr key={s.device_id} className="border-t">
                  <td className="py-1.5">
                    <Link to={`/devices/${s.device_id}`} className="text-sky-700 hover:underline">
                      {s.hostname}
                    </Link>
                  </td>
                  <td>
                    <StatusBadge status={s.status} />
                  </td>
                  <td>{[s.vendor, s.model].filter(Boolean).join(" ")}</td>
                  <td>{s.firmware_version}</td>
                  <td>{s.fabrics.join(", ")}</td>
                  <td className="text-right">
                    {s.ports_online} / {s.ports_total}
                  </td>
                  <td className={`text-right ${s.ports_with_errors ? "text-amber-700" : ""}`}>{s.ports_with_errors}</td>
                  <td className="text-right">{s.logins}</td>
                  <td className="text-right">{s.zones}</td>
                  <td className="text-slate-500">{formatDate(s.discovered_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <section className="rounded-lg bg-white p-4 shadow">
        <h2 className="mb-2 font-medium">Where is this WWPN?</h2>
        <form
          className="mb-3 flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            setSearch(query.trim());
          }}
        >
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="WWPN, alias or host name"
            aria-label="WWPN, alias or host name"
            className="w-96 rounded border border-slate-300 px-2 py-1 text-sm"
          />
          <button type="submit" className="rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700">
            Search
          </button>
        </form>
        {found.error && <p className="text-sm text-red-600">{found.error.message}</p>}
        {found.data && <LoginTable logins={found.data} showSwitch />}
      </section>
    </div>
  );
}
