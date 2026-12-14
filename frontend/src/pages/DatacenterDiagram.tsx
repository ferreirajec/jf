import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Background, Controls, MiniMap, ReactFlow, useNodesState, useReactFlow, type Node } from "@xyflow/react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../services/api";
import { DcEdgeLine, type DcFlowEdge } from "../topology/DcEdge";
import {
  DcGroupBox,
  DcNodeCard,
  LaneNode,
  type DcFlowNode,
  type DcGroupFlowNode,
  type LaneFlowNode,
} from "../topology/DcNodes";
import type { Datacenter, DcEdge, DcEdgeKind, DcLayer, DcNode, Role } from "../types/api";
import {
  EDGE_COLOR,
  EDGE_KINDS,
  EDGE_LABEL,
  LAYERS,
  STATUS_COLOR,
  edgeLabel,
  edgeIssues,
  edgeStatus,
  edgeVlans,
  filterDatacenter,
  groupOf,
  layoutDatacenter,
  linkLabel,
  linksOf,
  spreadEnds,
  vlanText,
} from "../utils/datacenter";

const MISMATCH_COLOR = "#c026d3"; // VLAN mismatch between a host NIC and its switch port

const nodeTypes = { dc: DcNodeCard, dcgroup: DcGroupBox, lane: LaneNode };
const ARRANGERS: Role[] = ["admin", "operator", "network-engineer", "storage-engineer"];
const PREFIX = "dc:";
const edgeTypes = { dcedge: DcEdgeLine };

type AnyNode = DcFlowNode | DcGroupFlowNode | LaneFlowNode;
type Selection = { kind: "node" | "group" | "edge"; id: string } | null;

function toFlow(dc: Datacenter, ignoreSaved: boolean): AnyNode[] {
  const layout = layoutDatacenter(dc, ignoreSaved);
  const lanes: AnyNode[] = layout.lanes.map((l) => ({
    id: `lane:${l.layer}`,
    type: "lane",
    position: { x: l.box.x, y: l.box.y },
    width: l.box.w,
    height: l.box.h,
    data: {
      label: l.label,
      count: dc.nodes.filter((n) => n.layer === l.layer).length,
    },
    draggable: false,
    selectable: false,
    zIndex: -2,
  }));
  const groups: AnyNode[] = dc.groups
    .filter((g) => layout.groups[g.id])
    .map((g) => {
      const box = layout.groups[g.id];
      return {
        id: g.id,
        type: "dcgroup",
        position: { x: box.x, y: box.y },
        width: box.w,
        height: box.h,
        data: { group: g },
        zIndex: -1,
      };
    });
  const nodes: AnyNode[] = dc.nodes.map((n) => ({
    id: n.id,
    type: "dc",
    position: layout.nodes[n.id] ?? { x: 0, y: 0 },
    data: { node: n },
    ...(n.group && layout.groups[n.group] ? { parentId: n.group, extent: "parent" as const } : {}),
  }));
  // Parents before their children.
  return [...lanes, ...groups, ...nodes];
}

export function DatacenterDiagram() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { fitView } = useReactFlow();
  const [site, setSite] = useState("");
  const [layers, setLayers] = useState<Set<DcLayer>>(new Set(LAYERS.map(([l]) => l)));
  const [external, setExternal] = useState(true);
  const [kinds, setKinds] = useState<Set<DcEdgeKind>>(new Set(EDGE_KINDS.map(([k]) => k)));
  const [portLabels, setPortLabels] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [selection, setSelection] = useState<Selection>(null);

  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const canArrange = !!me.data && ARRANGERS.includes(me.data.role);
  const query = useQuery({
    queryKey: ["topology", "datacenter", site],
    queryFn: () => api.datacenter(site),
  });
  const data = useMemo(
    () => (query.data ? filterDatacenter(query.data, layers, external, kinds) : undefined),
    [query.data, layers, external, kinds],
  );
  const [nodes, setNodes, onNodesChange] = useNodesState<AnyNode>([]);

  const place = (ignoreSaved: boolean) => {
    if (!data) return;
    setNodes(toFlow(data, ignoreSaved));
    setDirty(ignoreSaved);
    requestAnimationFrame(() => fitView({ padding: 0.08 }));
  };
  // Re-placed when what is drawn changes; hiding a kind of link keeps the boxes where they are.
  const boxes = useMemo(() => (data ? { ...data, edges: [] } : undefined), [query.data, layers, external]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => place(false), [boxes]); // eslint-disable-line react-hooks/exhaustive-deps

  const edges: DcFlowEdge[] = useMemo(() => {
    if (!data) return [];
    // Where everything is now (dragging included), to run each edge downwards.
    const pos = new Map<string, { x: number; y: number }>();
    for (const n of nodes) {
      const parent = n.parentId ? nodes.find((p) => p.id === n.parentId) : undefined;
      pos.set(
        n.id,
        parent
          ? {
              x: parent.position.x + n.position.x,
              y: parent.position.y + n.position.y,
            }
          : n.position,
      );
    }
    const shifts = spreadEnds(data.edges, pos);
    return data.edges.map((e) => {
      const flip = (pos.get(e.source)?.y ?? 0) > (pos.get(e.target)?.y ?? 0);
      const status = edgeStatus(e);
      const chosen = selection?.kind === "edge" && selection.id === e.id;
      const mismatch = edgeIssues(e).length > 0;
      return {
        id: e.id,
        source: flip ? e.target : e.source,
        target: flip ? e.source : e.target,
        type: "dcedge",
        data: {
          ...edgeData(e, flip, portLabels),
          ...ends(
            shifts.get(`${e.id}|${flip ? e.target : e.source}`),
            shifts.get(`${e.id}|${flip ? e.source : e.target}`),
          ),
        },
        zIndex: 1,
        style: {
          stroke: chosen ? "#f59e0b" : status === "down" ? "#dc2626" : mismatch ? MISMATCH_COLOR : EDGE_COLOR[e.kind],
          strokeWidth: 1 + Math.min(e.links.length, 4) * 0.6,
          strokeDasharray: status === "ok" ? (e.kind === "storage" ? "2 3" : undefined) : "6 4",
        },
      } satisfies DcFlowEdge;
    });
  }, [data, nodes, portLabels, selection]);

  const save = useMutation({
    mutationFn: () =>
      api.saveTopologyPositions(
        nodes
          .filter((n) => n.type !== "lane")
          .map((n) => ({
            key: PREFIX + n.id,
            x: Math.round(n.position.x),
            y: Math.round(n.position.y),
          })),
      ),
    onSuccess: () => {
      setDirty(false);
      qc.invalidateQueries({ queryKey: ["topology", "datacenter"] });
    },
  });
  const reset = useMutation({
    mutationFn: () => api.resetTopologyPositions("datacenter"),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["topology", "datacenter"] }),
  });

  const toggleKind = (kind: DcEdgeKind) =>
    setKinds((now) => {
      const next = new Set(now);
      if (next.has(kind)) next.delete(kind);
      else next.add(kind);
      return next;
    });
  const toggle = (layer: DcLayer) =>
    setLayers((now) => {
      const next = new Set(now);
      if (next.has(layer)) next.delete(layer);
      else next.add(layer);
      return next;
    });

  const counts = query.data?.counts ?? {};
  const selNode = selection?.kind === "node" ? data?.nodes.find((n) => n.id === selection.id) : undefined;
  const selGroup = selection?.kind === "group" ? data?.groups.find((g) => g.id === selection.id) : undefined;
  const selEdge = selection?.kind === "edge" ? data?.edges.find((e) => e.id === selection.id) : undefined;
  const labelOf = (id: string) =>
    data?.nodes.find((n) => n.id === id)?.label ?? data?.groups.find((g) => g.id === id)?.label ?? id;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-slate-500">
          {counts.network ?? 0} network · {counts.compute ?? 0} compute ({counts.vms ?? 0} VMs) · {counts.san ?? 0} SAN
          · {counts.storage ?? 0} storage · {counts.links ?? 0} links
        </p>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <label className="flex items-center gap-1">
            Site
            <select className="rounded border px-2 py-1" value={site} onChange={(e) => setSite(e.target.value)}>
              <option value="">all</option>
              {query.data?.sites.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          {LAYERS.map(([layer, label]) => (
            <label key={layer} className="flex items-center gap-1">
              <input type="checkbox" checked={layers.has(layer)} onChange={() => toggle(layer)} />
              {label}
            </label>
          ))}
          <span className="flex items-center gap-2 border-l pl-3" aria-label="Kinds of link">
            Links
            {EDGE_KINDS.map(([kind, label]) => (
              <label key={kind} className="flex items-center gap-1">
                <input
                  type="checkbox"
                  aria-label={`${label} links`}
                  checked={kinds.has(kind)}
                  onChange={() => toggleKind(kind)}
                />
                <span className="inline-block h-0.5 w-3" style={{ background: EDGE_COLOR[kind] }} />
                {label}
              </label>
            ))}
          </span>
          <label className="flex items-center gap-1 border-l pl-3">
            <input type="checkbox" checked={external} onChange={(e) => setExternal(e.target.checked)} />
            Unmanaged neighbours
          </label>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={portLabels} onChange={(e) => setPortLabels(e.target.checked)} />
            Port labels
          </label>
          <button onClick={() => place(true)} className="rounded border px-3 py-1 hover:bg-slate-100">
            Auto layout
          </button>
          {canArrange && (
            <>
              <button
                onClick={() => save.mutate()}
                disabled={!dirty || save.isPending}
                className="rounded bg-slate-900 px-3 py-1 text-white hover:bg-slate-700 disabled:opacity-40"
              >
                Save layout
              </button>
              <button
                onClick={() => confirm("Forget the saved positions of the data center diagram?") && reset.mutate()}
                className="text-slate-500 hover:underline"
              >
                Reset saved
              </button>
            </>
          )}
        </div>
      </div>
      {(query.error || save.error || reset.error) && (
        <p role="alert" className="text-sm text-red-600">
          {(query.error ?? save.error ?? reset.error)?.message}
        </p>
      )}

      <div className="flex gap-3">
        <div
          className="relative h-[calc(100vh-230px)] min-h-[420px] flex-1 overflow-hidden rounded-lg border bg-white shadow"
          aria-label="Data center diagram"
          role="figure"
        >
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            onNodesChange={onNodesChange}
            onNodeDragStop={() => setDirty(true)}
            onNodeClick={(_, n) =>
              n.type !== "lane" &&
              setSelection({
                kind: n.type === "dcgroup" ? "group" : "node",
                id: n.id,
              })
            }
            onNodeDoubleClick={(_, n) => {
              const d = n.type === "dc" ? (n as DcFlowNode).data.node : undefined;
              if (d?.device_id) navigate(`/devices/${d.device_id}`);
              else if (d?.compute_host_id) navigate(`/compute?tab=hosts`);
            }}
            onEdgeClick={(_, e) => setSelection({ kind: "edge", id: e.id })}
            onPaneClick={() => setSelection(null)}
            nodesConnectable={false}
            minZoom={0.05}
            proOptions={{ hideAttribution: true }}
            fitView
          >
            <Background gap={24} color="#e2e8f0" />
            <Controls showInteractive={false} />
            <MiniMap
              pannable
              zoomable
              position="bottom-right"
              style={{ width: 160, height: 110 }}
              nodeColor={(n: Node) =>
                n.type === "dc"
                  ? STATUS_COLOR[(n as DcFlowNode).data.node.status]
                  : n.type === "dcgroup"
                    ? "#e2e8f0"
                    : "#f8fafc"
              }
            />
          </ReactFlow>
          {data && data.nodes.length === 0 && (
            <p className="pointer-events-none absolute inset-0 flex items-center justify-center p-8 text-center text-slate-500">
              Nothing to draw yet. Add switches, SAN switches, storage arrays and the virtualisation managers, run a
              discovery, and the data center appears here with the cables between its layers.
            </p>
          )}
        </div>

        <aside
          className={`${selNode?.ports?.length ? "w-[26rem]" : "w-80"} shrink-0 space-y-3 overflow-y-auto rounded-lg bg-white p-4 text-sm shadow`}
          aria-label="Details"
        >
          {!selection && <Legend />}
          {selNode && data && (
            <>
              <h2 className="font-medium">{selNode.label}</h2>
              <p className="flex items-center gap-1.5">
                <span
                  className="inline-block h-2.5 w-2.5 rounded-full"
                  style={{ background: STATUS_COLOR[selNode.status] }}
                />
                {selNode.status} · {selNode.layer}
                {groupOf(data, selNode.group) && ` · ${groupOf(data, selNode.group)?.label}`}
              </p>
              {selNode.management_ip && <p className="font-mono text-xs">{selNode.management_ip}</p>}
              <ul className="space-y-0.5 text-xs text-slate-600">
                {selNode.lines.map((l, i) => (
                  <li key={i}>{l}</li>
                ))}
              </ul>
              {selNode.device_id != null && (
                <Link to={`/devices/${selNode.device_id}`} className="block text-sky-700 hover:underline">
                  Open device page →
                </Link>
              )}
              {selNode.compute_host_id != null && (
                <Link to="/compute?tab=hosts" className="block text-sky-700 hover:underline">
                  Open in Compute →
                </Link>
              )}
              {!!selNode.ports?.length && <Ports node={selNode} />}
              {!!selNode.vmkernels?.length && <Vmkernels node={selNode} />}
              <Links data={data} id={selNode.id} />
            </>
          )}
          {selGroup && data && (
            <>
              <h2 className="font-medium">{selGroup.label}</h2>
              <p className="text-xs text-slate-600">{selGroup.detail}</p>
              <p className="text-xs">
                {data.nodes.filter((n) => n.group === selGroup.id).length} member(s) · {selGroup.status}
              </p>
              <ul className="text-xs">
                {data.nodes
                  .filter((n) => n.group === selGroup.id)
                  .map((n) => (
                    <li key={n.id}>{n.label}</li>
                  ))}
              </ul>
              <Links data={data} id={selGroup.id} />
            </>
          )}
          {selEdge && <EdgeDetails edge={selEdge} labelOf={labelOf} />}
        </aside>
      </div>
    </div>
  );
}

/** What an edge shows: with port labels, each port by its end of a single cable (and the
 * VLANs in the middle); otherwise the VLANs of iSCSI links and the number of cables. */
function edgeData(
  e: DcEdge,
  flip: boolean,
  portLabels: boolean,
): Pick<NonNullable<DcFlowEdge["data"]>, "label" | "ends"> {
  const shown = flip ? swap(e) : e;
  const count = e.links.length > 1 ? `×${e.links.length}` : "";
  const vlans = vlanText(edgeVlans(e), portLabels ? 4 : 2);
  if (portLabels && e.links.length === 1) {
    // The VLANs go by the lower end (the host's NIC, under its switch), not in the middle,
    // where the cables of one host cross.
    const [l] = shown.links;
    const lower = [l.target_port, vlanText(l.vlans, 2)].filter(Boolean).join(" · ");
    return { ends: [l.source_port, lower || null] };
  }
  if (portLabels) return { label: [edgeLabel(shown), vlans].filter(Boolean).join(" · ") };
  return {
    label: (e.kind === "iscsi" ? [vlans, count] : [count]).filter(Boolean).join(" ") || undefined,
  };
}

function ends(source?: { shift: number; rank: number }, target?: { shift: number; rank: number }) {
  return {
    sourceShift: source?.shift ?? 0,
    targetShift: target?.shift ?? 0,
    sourceRank: source?.rank ?? 0,
    targetRank: target?.rank ?? 0,
  };
}

function swap(e: DcEdge): DcEdge {
  return {
    ...e,
    links: e.links.map((l) => ({
      ...l,
      source_port: l.target_port,
      target_port: l.source_port,
    })),
  };
}

function Legend() {
  return (
    <div className="space-y-2 text-slate-600">
      <p>
        The whole data center in four bands: the network, the hypervisor hosts by cluster (with SimpliVity), the SAN
        fabrics and the storage arrays, and the cables between them.
      </p>
      <ul className="space-y-1 text-xs">
        {(Object.keys(EDGE_LABEL) as DcEdge["kind"][]).map((k) => (
          <li key={k} className="flex items-center gap-2">
            <span
              className="inline-block w-8 border-t-2"
              style={{
                borderColor: EDGE_COLOR[k],
                borderStyle: k === "storage" ? "dotted" : "solid",
              }}
            />
            {EDGE_LABEL[k]}
          </li>
        ))}
        <li className="flex items-center gap-2">
          <span className="inline-block w-8 border-t-2 border-dashed border-slate-500" />
          seen from one end only
        </li>
        <li className="flex items-center gap-2">
          <span className="inline-block w-8 border-t-2 border-dashed border-red-600" />
          link down
        </li>
        <li className="flex items-center gap-2">
          <span className="inline-block w-8 border-t-2" style={{ borderColor: MISMATCH_COLOR }} />
          VLANs of the host not carried by the switch port
        </li>
      </ul>
      <p className="text-xs">
        Click a box or a link for details, double-click a device to open it. Drag to arrange, then Save layout.
      </p>
    </div>
  );
}

function Links({ data, id }: { data: Datacenter; id: string }) {
  const rows = linksOf(data, id);
  if (rows.length === 0) return <p className="pt-2 text-xs text-slate-500">No links found.</p>;
  return (
    <>
      <h3 className="pt-2 font-medium">Links ({rows.length})</h3>
      <ul className="space-y-1 text-xs">
        {rows.map((r, i) => (
          <li key={i} className={r.status === "down" ? "text-red-700" : ""}>
            <span className="font-mono">{r.mine ?? "?"}</span> → {r.other}{" "}
            <span className="font-mono">{r.theirs ?? "?"}</span>
            <span className="text-slate-500">
              {" "}
              · {EDGE_LABEL[r.kind]}
              {r.vlans.length > 0 && ` · ${vlanText(r.vlans, 6)}`}
              {r.roles.length > 0 && r.kind !== "storage" && ` · ${r.roles.join(", ")}`}
              {r.detail && ` · ${r.detail}`}
              {r.status !== "ok" && ` · ${r.status}`}
            </span>
            {r.issues.map((i) => (
              <span key={i} className="block text-fuchsia-800">
                ⚠ {i}
              </span>
            ))}
          </li>
        ))}
      </ul>
    </>
  );
}

function EdgeDetails({ edge, labelOf }: { edge: DcEdge; labelOf: (id: string) => string }) {
  const hasVlans = edge.kind === "ethernet" || edge.kind === "iscsi";
  return (
    <>
      <h2 className="font-medium">
        {labelOf(edge.source)} ↔ {labelOf(edge.target)}
      </h2>
      <p className="text-xs text-slate-500">{EDGE_LABEL[edge.kind]}</p>
      <table className="w-full text-xs">
        <thead className="text-left text-slate-500">
          <tr>
            <th className="font-medium">Ports</th>
            {hasVlans && <th className="font-medium">VLANs / roles</th>}
            <th className="font-medium">Detail</th>
          </tr>
        </thead>
        <tbody>
          {edge.links.map((l, i) => (
            <tr key={i} className={`border-t ${l.status === "down" ? "text-red-700" : ""}`}>
              <td className="py-1 font-mono">{linkLabel(l)}</td>
              {hasVlans && (
                <td className="py-1">
                  {(l.vlans ?? []).join(", ") || "untagged"}
                  {!!l.roles?.length && <span className="block text-slate-500">{l.roles.join(", ")}</span>}
                  {l.switch_vlans && <span className="block text-slate-500">switch port: {l.switch_vlans}</span>}
                  {(l.issues ?? []).map((i) => (
                    <span key={i} className="block text-fuchsia-800">
                      ⚠ {i}
                    </span>
                  ))}
                </td>
              )}
              <td className="py-1">
                {[l.detail, l.status === "ok" ? null : l.status].filter(Boolean).join(" · ") || "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

const ROLE_STYLE: Record<string, string> = {
  iscsi: "bg-sky-100 text-sky-800",
  nfs: "bg-teal-100 text-teal-800",
  management: "bg-slate-200 text-slate-700",
  vmotion: "bg-amber-100 text-amber-800",
  "live-migration": "bg-amber-100 text-amber-800",
  smb: "bg-cyan-100 text-cyan-800",
  storage: "bg-cyan-100 text-cyan-800",
  cluster: "bg-indigo-100 text-indigo-800",
  vsan: "bg-violet-100 text-violet-800",
  vm: "bg-emerald-100 text-emerald-800",
};

function Roles({ roles }: { roles: string[] }) {
  return (
    <>
      {roles.map((r) => (
        <span
          key={r}
          className={`mr-1 rounded px-1 py-px text-[10px] ${ROLE_STYLE[r] ?? "bg-slate-100 text-slate-600"}`}
        >
          {r}
        </span>
      ))}
    </>
  );
}

/** Each NIC and HBA of a host: what it carries and where it is plugged in. */
function Ports({ node }: { node: DcNode }) {
  const ports = node.ports ?? [];
  return (
    <>
      <h3 className="pt-2 font-medium">Ports ({ports.length})</h3>
      <table className="w-full text-xs" aria-label="Host ports">
        <thead className="text-left text-slate-500">
          <tr>
            <th className="font-medium">Port</th>
            <th className="font-medium">Carries</th>
            <th className="font-medium">Plugged into</th>
          </tr>
        </thead>
        <tbody>
          {ports.map((p) => (
            <tr key={p.name} className={`border-t align-top ${p.status === "down" ? "text-red-700" : ""}`}>
              <td className="py-1">
                <span className="font-mono">{p.name}</span>
                <span className="block text-[10px] uppercase text-slate-400">
                  {p.kind === "nic" ? (p.speed_mbps ? `nic ${p.speed_mbps / 1000}G` : "nic") : p.kind}
                  {p.status === "down" && " · down"}
                </span>
              </td>
              <td className="py-1">
                <Roles roles={p.roles} />
                {p.vlans.length > 0 && <span className="block">{vlanText(p.vlans, 6)}</span>}
                {p.kind === "iscsi" && p.portgroups.length > 0 && (
                  <span className="block text-slate-500">bound: {p.portgroups.join(", ")}</span>
                )}
                {p.kind === "nic" && p.portgroups.length > 0 && (
                  <span className="block text-slate-500" title={p.portgroups.join(", ")}>
                    {p.portgroups.length} port group(s)
                  </span>
                )}
                {p.kind !== "iscsi" && p.roles.length === 0 && p.vlans.length === 0 && "—"}
              </td>
              <td className="py-1">
                {p.kind === "iscsi" ? (
                  (p.targets ?? []).map((t) => (
                    <span key={t} className="block font-mono">
                      {t}
                    </span>
                  ))
                ) : p.switch ? (
                  <>
                    {p.switch} <span className="font-mono">{p.switch_port}</span>
                    {p.switch_vlans && <span className="block text-slate-500">{p.switch_vlans}</span>}
                    {(p.issues ?? []).map((i) => (
                      <span key={i} className="block text-fuchsia-800">
                        ⚠ {i}
                      </span>
                    ))}
                  </>
                ) : (
                  <span className="text-slate-400">not found</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function Vmkernels({ node }: { node: DcNode }) {
  return (
    <>
      <h3 className="pt-2 font-medium">Host interfaces</h3>
      <table className="w-full text-xs" aria-label="Host interfaces">
        <thead className="text-left text-slate-500">
          <tr>
            <th className="font-medium">Interface</th>
            <th className="font-medium">IP / VLAN</th>
            <th className="font-medium">Services · uplinks</th>
          </tr>
        </thead>
        <tbody>
          {(node.vmkernels ?? []).map((v) => (
            <tr key={v.name} className="border-t align-top">
              <td className="py-1 font-mono">{v.name}</td>
              <td className="py-1">
                <span className="font-mono">{v.ip ?? "—"}</span>
                <span className="block text-slate-500">
                  {v.vlan ? `VLAN ${v.vlan}` : "untagged"}
                  {v.mtu ? ` · MTU ${v.mtu}` : ""}
                </span>
              </td>
              <td className="py-1">
                <Roles roles={v.services} />
                <span className="block font-mono text-slate-500">{v.uplinks.join(", ") || "—"}</span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
