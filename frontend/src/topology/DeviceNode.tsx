import { Handle, Position, type NodeProps, type Node } from "@xyflow/react";
import type { TopologyNode } from "../types/api";

export type ColorBy = "status" | "health";
export type DeviceNodeData = { node: TopologyNode; colorBy: ColorBy; selected?: boolean };
export type DeviceFlowNode = Node<DeviceNodeData, "device">;

const STATUS_COLORS: Record<string, string> = {
  online: "#059669",
  unreachable: "#dc2626",
  maintenance: "#d97706",
  unknown: "#94a3b8",
};
const HEALTH_COLORS: Record<string, string> = {
  ok: "#059669",
  warning: "#d97706",
  critical: "#dc2626",
  unknown: "#94a3b8",
};

export function nodeColor(node: TopologyNode, colorBy: ColorBy): string {
  if (node.kind === "external") return "#cbd5e1";
  const value = colorBy === "status" ? node.status : node.health_status;
  return (colorBy === "status" ? STATUS_COLORS : HEALTH_COLORS)[value ?? "unknown"] ?? "#94a3b8";
}

export function DeviceNode({ data, selected }: NodeProps<DeviceFlowNode>) {
  const n = data.node;
  const external = n.kind === "external";
  const color = nodeColor(n, data.colorBy);
  const subtitle = external ? n.platform ?? "not in inventory" : [n.vendor, n.model].filter(Boolean).join(" ");
  const state = data.colorBy === "status" ? n.status : n.health_status;
  return (
    <div
      className={`w-[210px] rounded-md border-2 bg-white px-3 py-2 text-left text-xs shadow-sm ${
        external ? "border-dashed text-slate-500" : ""
      } ${selected ? "ring-2 ring-sky-500" : ""}`}
      style={{ borderColor: color }}
      title={n.description ?? undefined}
    >
      <Handle type="target" position={Position.Top} className="!h-1.5 !w-1.5 !min-w-0 !border-0 !bg-slate-400" />
      <div className="flex items-center gap-1.5">
        <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: color }} />
        <span className={`truncate text-sm font-medium ${external ? "" : "text-slate-900"}`}>{n.label}</span>
      </div>
      <div className="truncate text-slate-500">{subtitle || "—"}</div>
      <div className="flex justify-between font-mono text-[11px] text-slate-500">
        <span>{n.management_ip ?? ""}</span>
        {!external && <span className="font-sans">{state}</span>}
      </div>
      <Handle type="source" position={Position.Bottom} className="!h-1.5 !w-1.5 !min-w-0 !border-0 !bg-slate-400" />
    </div>
  );
}
