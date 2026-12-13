import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  useNodesState,
  useReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../services/api";
import {
  DcGroupBox,
  DcNodeCard,
  LaneNode,
  type DcFlowNode,
  type DcGroupFlowNode,
  type LaneFlowNode,
} from "../topology/DcNodes";
import type { Datacenter, DcEdge, DcLayer, Role } from "../types/api";
import {
  EDGE_COLOR,
  EDGE_LABEL,
  LAYERS,
  STATUS_COLOR,
  edgeLabel,
  edgeStatus,
  filterDatacenter,
  groupOf,
  layoutDatacenter,
  linkLabel,
  linksOf,
} from "../utils/datacenter";

const nodeTypes = { dc: DcNodeCard, dcgroup: DcGroupBox, lane: LaneNode };
const ARRANGERS: Role[] = ["admin", "operator", "network-engineer", "storage-engineer"];
const PREFIX = "dc:";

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
    data: { label: l.label, count: dc.nodes.filter((n) => n.layer === l.layer).length },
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
  const [portLabels, setPortLabels] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [selection, setSelection] = useState<Selection>(null);

  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const canArrange = !!me.data && ARRANGERS.includes(me.data.role);
  const query = useQuery({ queryKey: ["topology", "datacenter", site], queryFn: () => api.datacenter(site) });
  const data = useMemo(
    () => (query.data ? filterDatacenter(query.data, layers, external) : undefined),
    [query.data, layers, external],
  );
  const [nodes, setNodes, onNodesChange] = useNodesState<AnyNode>([]);

  const place = (ignoreSaved: boolean) => {
    if (!data) return;
    setNodes(toFlow(data, ignoreSaved));
    setDirty(ignoreSaved);
    requestAnimationFrame(() => fitView({ padding: 0.08 }));
  };
  useEffect(() => place(false), [data]); // eslint-disable-line react-hooks/exhaustive-deps

  const edges: Edge[] = useMemo(() => {
    if (!data) return [];
    // Where everything is now (dragging included), to run each edge downwards.
    const pos = new Map<string, { x: number; y: number }>();
    for (const n of nodes) {
      const parent = n.parentId ? nodes.find((p) => p.id === n.parentId) : undefined;
      pos.set(n.id, parent ? { x: parent.position.x + n.position.x, y: parent.position.y + n.position.y } : n.position);
    }
    return data.edges.map((e) => {
      const flip = (pos.get(e.source)?.y ?? 0) > (pos.get(e.target)?.y ?? 0);
      const status = edgeStatus(e);
      const chosen = selection?.kind === "edge" && selection.id === e.id;
      return {
        id: e.id,
        source: flip ? e.target : e.source,
        target: flip ? e.source : e.target,
        label: portLabels ? edgeLabel(flip ? swap(e) : e) : e.links.length > 1 ? `×${e.links.length}` : undefined,
        labelStyle: { fontSize: 10, fill: "#475569" },
        labelBgStyle: { fill: "#f8fafc" },
        zIndex: 1,
        style: {
          stroke: chosen ? "#0284c7" : status === "down" ? "#dc2626" : EDGE_COLOR[e.kind],
          strokeWidth: 1 + Math.min(e.links.length, 4) * 0.6,
          strokeDasharray: status === "ok" ? (e.kind === "storage" ? "2 3" : undefined) : "6 4",
        },
      } satisfies Edge;
    });
  }, [data, nodes, portLabels, selection]);

  const save = useMutation({
    mutationFn: () =>
      api.saveTopologyPositions(
        nodes
          .filter((n) => n.type !== "lane")
          .map((n) => ({ key: PREFIX + n.id, x: Math.round(n.position.x), y: Math.round(n.position.y) })),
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
          {counts.network ?? 0} network · {counts.compute ?? 0} compute ({counts.vms ?? 0} VMs) · {counts.san ?? 0} SAN ·{" "}
          {counts.storage ?? 0} storage · {counts.links ?? 0} links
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
          <label className="flex items-center gap-1">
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
            onNodesChange={onNodesChange}
            onNodeDragStop={() => setDirty(true)}
            onNodeClick={(_, n) =>
              n.type !== "lane" && setSelection({ kind: n.type === "dcgroup" ? "group" : "node", id: n.id })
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

        <aside className="w-80 shrink-0 space-y-3 overflow-y-auto rounded-lg bg-white p-4 text-sm shadow" aria-label="Details">
          {!selection && <Legend />}
          {selNode && data && (
            <>
              <h2 className="font-medium">{selNode.label}</h2>
              <p className="flex items-center gap-1.5">
                <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: STATUS_COLOR[selNode.status] }} />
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

function swap(e: DcEdge): DcEdge {
  return { ...e, links: e.links.map((l) => ({ ...l, source_port: l.target_port, target_port: l.source_port })) };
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
              style={{ borderColor: EDGE_COLOR[k], borderStyle: k === "storage" ? "dotted" : "solid" }}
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
              {r.detail && ` · ${r.detail}`}
              {r.status !== "ok" && ` · ${r.status}`}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

function EdgeDetails({ edge, labelOf }: { edge: DcEdge; labelOf: (id: string) => string }) {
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
            <th className="font-medium">Detail</th>
          </tr>
        </thead>
        <tbody>
          {edge.links.map((l, i) => (
            <tr key={i} className={`border-t ${l.status === "down" ? "text-red-700" : ""}`}>
              <td className="py-1 font-mono">{linkLabel(l)}</td>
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
