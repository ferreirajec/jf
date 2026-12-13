import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useNodesState,
  useReactFlow,
  type Edge,
  type NodeMouseHandler,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { HealthBadge } from "../components/HealthBadge";
import { StatusBadge } from "../components/StatusBadge";
import { api } from "../services/api";
import { DatacenterDiagram } from "./DatacenterDiagram";
import { DeviceNode, nodeColor, type ColorBy, type DeviceFlowNode } from "../topology/DeviceNode";
import { edgeConfirmed, edgeLabel, layoutGraph, linkLabel } from "../topology/layout";
import type { Role, TopologyEdge } from "../types/api";

const nodeTypes = { device: DeviceNode };
const ARRANGERS: Role[] = ["admin", "operator", "network-engineer", "storage-engineer"];

type Selection = { kind: "node"; id: string } | { kind: "edge"; id: string } | null;

function TopologyCanvas() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { fitView } = useReactFlow();
  const [site, setSite] = useState("");
  const [external, setExternal] = useState(true);
  const [portLabels, setPortLabels] = useState(true);
  const [colorBy, setColorBy] = useState<ColorBy>("status");
  const [dirty, setDirty] = useState(false);
  const [selection, setSelection] = useState<Selection>(null);

  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const canArrange = !!me.data && ARRANGERS.includes(me.data.role);
  const topology = useQuery({
    queryKey: ["topology", site, external],
    queryFn: () => api.topology({ site, external }),
  });
  const [nodes, setNodes, onNodesChange] = useNodesState<DeviceFlowNode>([]);

  const placeNodes = (ignoreSaved: boolean) => {
    const data = topology.data;
    if (!data) return;
    const pos = layoutGraph(data.nodes, data.edges, ignoreSaved);
    setNodes(
      data.nodes.map((n) => ({
        id: n.id,
        type: "device",
        position: pos[n.id],
        data: { node: n, colorBy },
        draggable: true,
      })),
    );
    setDirty(ignoreSaved);
    requestAnimationFrame(() => fitView({ padding: 0.15 }));
  };

  // New data: lay out again (saved positions win).
  useEffect(() => placeNodes(false), [topology.data]); // eslint-disable-line react-hooks/exhaustive-deps
  // Colour mode only changes node data, not positions.
  useEffect(() => {
    setNodes((ns) => ns.map((n) => ({ ...n, data: { ...n.data, colorBy } })));
  }, [colorBy, setNodes]);

  // Edges go from the upper node's bottom handle to the lower node's top handle.
  const edges: Edge[] = useMemo(() => {
    const y = new Map(nodes.map((n) => [n.id, n.position.y]));
    return (topology.data?.edges ?? []).map((e) => {
      const flip = (y.get(e.source) ?? 0) > (y.get(e.target) ?? 0);
      const confirmed = edgeConfirmed(e);
      return {
        id: e.id,
        source: flip ? e.target : e.source,
        target: flip ? e.source : e.target,
        label: portLabels ? edgeLabel(flip ? { ...e, links: e.links.map(swap) } : e) : undefined,
        labelStyle: { fontSize: 10, fill: "#475569" },
        labelBgStyle: { fill: "#f8fafc" },
        style: {
          // Fibre Channel ISLs in violet, Ethernet links in slate.
          stroke:
            selection?.kind === "edge" && selection.id === e.id
              ? "#0284c7"
              : e.links.every((l) => l.protocols.includes("fc"))
                ? "#7c3aed"
                : "#64748b",
          strokeWidth: 1 + Math.min(e.links.length, 4) * 0.75,
          strokeDasharray: confirmed ? undefined : "5 4",
        },
        type: "default",
      } satisfies Edge;
    });
  }, [topology.data, nodes, portLabels, selection]);

  const save = useMutation({
    mutationFn: () =>
      api.saveTopologyPositions(
        nodes.map((n) => ({ key: n.id, x: Math.round(n.position.x), y: Math.round(n.position.y) })),
      ),
    onSuccess: () => {
      setDirty(false);
      qc.invalidateQueries({ queryKey: ["topology"] });
    },
  });
  const reset = useMutation({
    mutationFn: () => api.resetTopologyPositions("network"),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["topology"] }),
  });

  const onNodeDoubleClick: NodeMouseHandler<DeviceFlowNode> = (_, node) => {
    if (node.data.node.device_id) navigate(`/devices/${node.data.node.device_id}`);
  };

  const data = topology.data;
  const selectedNode = selection?.kind === "node" ? data?.nodes.find((n) => n.id === selection.id) : undefined;
  const selectedEdge = selection?.kind === "edge" ? data?.edges.find((e) => e.id === selection.id) : undefined;
  const labelOf = (id: string) => data?.nodes.find((n) => n.id === id)?.label ?? id;
  const nodeEdges = selectedNode ? (data?.edges ?? []).filter((e) => [e.source, e.target].includes(selectedNode.id)) : [];
  const deviceCount = data?.nodes.filter((n) => n.kind === "device").length ?? 0;
  const externalCount = (data?.nodes.length ?? 0) - deviceCount;
  const linkCount = data?.edges.reduce((sum, e) => sum + e.links.length, 0) ?? 0;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-slate-500">
          {deviceCount} devices · {externalCount} neighbours not in the inventory · {linkCount} links (LLDP/CDP/FC)
        </p>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <label className="flex items-center gap-1">
            Site
            <select className="rounded border px-2 py-1" value={site} onChange={(e) => setSite(e.target.value)}>
              <option value="">all</option>
              {data?.sites.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-1">
            Colour by
            <select
              className="rounded border px-2 py-1"
              value={colorBy}
              onChange={(e) => setColorBy(e.target.value as ColorBy)}
            >
              <option value="status">status</option>
              <option value="health">health</option>
            </select>
          </label>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={external} onChange={(e) => setExternal(e.target.checked)} />
            Unmanaged neighbours
          </label>
          <label className="flex items-center gap-1">
            <input type="checkbox" checked={portLabels} onChange={(e) => setPortLabels(e.target.checked)} />
            Port labels
          </label>
          <button onClick={() => placeNodes(true)} className="rounded border px-3 py-1 hover:bg-slate-100">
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
                onClick={() => confirm("Forget the saved positions of every node?") && reset.mutate()}
                className="text-slate-500 hover:underline"
              >
                Reset saved
              </button>
            </>
          )}
        </div>
      </div>
      {(topology.error || save.error || reset.error) && (
        <p role="alert" className="text-sm text-red-600">
          {(topology.error ?? save.error ?? reset.error)?.message}
        </p>
      )}

      <div className="flex gap-3">
        <div className="relative h-[calc(100vh-230px)] min-h-[420px] flex-1 overflow-hidden rounded-lg border bg-white shadow">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            onNodesChange={onNodesChange}
            onNodeDragStop={() => setDirty(true)}
            onNodeClick={(_, n) => setSelection({ kind: "node", id: n.id })}
            onNodeDoubleClick={onNodeDoubleClick}
            onEdgeClick={(_, e) => setSelection({ kind: "edge", id: e.id })}
            onPaneClick={() => setSelection(null)}
            nodesConnectable={false}
            minZoom={0.1}
            proOptions={{ hideAttribution: true }}
            fitView
          >
            <Background gap={24} color="#e2e8f0" />
            <Controls showInteractive={false} />
            <MiniMap
              pannable
              zoomable
              position="top-right"
              style={{ width: 150, height: 100 }}
              nodeColor={(n) => nodeColor((n as DeviceFlowNode).data.node, colorBy)}
            />
          </ReactFlow>
          {data && data.nodes.length === 0 && (
            <p className="pointer-events-none absolute inset-0 flex items-center justify-center text-slate-500">
              No devices yet. Add devices and run a discovery to see their LLDP, CDP and FC neighbours here.
            </p>
          )}
        </div>

        <aside className="w-72 shrink-0 space-y-3 rounded-lg bg-white p-4 text-sm shadow" aria-label="Details">
          {!selection && (
            <div className="space-y-2 text-slate-500">
              <p>Click a node or a link for details. Double-click a device to open it.</p>
              <p>Drag nodes to arrange the map{canArrange ? ", then Save layout" : ""}.</p>
              <p>
                Dashed links were reported by one end only. Dashed boxes are neighbours that are not in the
                inventory.
              </p>
            </div>
          )}
          {selectedNode && (
            <>
              <h2 className="font-medium">{selectedNode.label}</h2>
              {selectedNode.kind === "device" ? (
                <div className="space-y-1">
                  <div className="flex gap-2">
                    {selectedNode.status && <StatusBadge status={selectedNode.status} />}
                    {selectedNode.health_status && <HealthBadge status={selectedNode.health_status} />}
                  </div>
                  <p>{[selectedNode.vendor, selectedNode.model].filter(Boolean).join(" ") || "—"}</p>
                  <p className="font-mono">{selectedNode.management_ip}</p>
                  {selectedNode.site && <p>Site {selectedNode.site}</p>}
                  <Link to={`/devices/${selectedNode.device_id}`} className="text-sky-700 hover:underline">
                    Open device page →
                  </Link>
                </div>
              ) : (
                <div className="space-y-1 text-slate-600">
                  <p>Not in the inventory.</p>
                  {selectedNode.platform && <p>{selectedNode.platform}</p>}
                  {selectedNode.management_ip && <p className="font-mono">{selectedNode.management_ip}</p>}
                  {selectedNode.description && <p className="text-xs">{selectedNode.description}</p>}
                </div>
              )}
              <h3 className="pt-2 font-medium">Links ({nodeEdges.reduce((s, e) => s + e.links.length, 0)})</h3>
              <ul className="space-y-1 font-mono text-xs">
                {nodeEdges.flatMap((e) => {
                  const mine = e.source === selectedNode.id;
                  const other = labelOf(mine ? e.target : e.source);
                  return e.links.map((l, i) => (
                    <li key={`${e.id}-${i}`}>
                      {(mine ? l.source_port : l.target_port) ?? "?"} → <span className="font-sans">{other}</span>{" "}
                      {(mine ? l.target_port : l.source_port) ?? "?"}
                    </li>
                  ));
                })}
              </ul>
            </>
          )}
          {selectedEdge && <EdgeDetails edge={selectedEdge} labelOf={labelOf} />}
        </aside>
      </div>
    </div>
  );
}

function swap(l: TopologyEdge["links"][number]) {
  return { ...l, source_port: l.target_port, target_port: l.source_port };
}

function EdgeDetails({ edge, labelOf }: { edge: TopologyEdge; labelOf: (id: string) => string }) {
  return (
    <>
      <h2 className="font-medium">
        {labelOf(edge.source)} ↔ {labelOf(edge.target)}
      </h2>
      <table className="w-full text-xs">
        <thead className="text-left text-slate-500">
          <tr>
            <th className="font-medium">Ports</th>
            <th className="font-medium">Seen by</th>
          </tr>
        </thead>
        <tbody>
          {edge.links.map((l, i) => (
            <tr key={i} className="border-t">
              <td className="py-1 font-mono">{linkLabel(l)}</td>
              <td className="py-1">
                {l.protocols.join("+").toUpperCase()} · {l.confirmed ? "both ends" : "one end"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

const VIEWS = [
  ["network", "Network map (LLDP/CDP)"],
  ["datacenter", "Data center diagram"],
] as const;

export function TopologyPage() {
  const [params, setParams] = useSearchParams();
  const view = params.get("view") === "datacenter" ? "datacenter" : "network";
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3 border-b">
        <h1 className="pb-2 text-xl font-semibold">Topology</h1>
        <nav className="flex gap-1 text-sm" aria-label="Topology views">
          {VIEWS.map(([key, label]) => (
            <button
              key={key}
              className={`-mb-px border-b-2 px-3 py-1.5 ${view === key ? "border-sky-600 font-medium text-sky-700" : "border-transparent text-slate-600"}`}
              aria-current={view === key ? "page" : undefined}
              onClick={() => setParams(key === "network" ? {} : { view: key })}
            >
              {label}
            </button>
          ))}
        </nav>
      </div>
      {/* A provider per view: each keeps its own viewport. */}
      <ReactFlowProvider key={view}>{view === "datacenter" ? <DatacenterDiagram /> : <TopologyCanvas />}</ReactFlowProvider>
    </div>
  );
}
