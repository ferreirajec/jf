import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import type { DcGroup, DcNode } from "../types/api";
import { NODE_H, NODE_W, STATUS_COLOR } from "../utils/datacenter";

export type DcFlowNode = Node<{ node: DcNode }, "dc">;
export type DcGroupFlowNode = Node<{ group: DcGroup }, "dcgroup">;
export type LaneFlowNode = Node<{ label: string; count: number }, "lane">;

const handle = "!h-1.5 !w-1.5 !min-w-0 !border-0 !bg-slate-400";

const KIND_LABEL: Record<DcNode["kind"], string> = {
  device: "",
  host: "hypervisor host",
  server: "server",
  "hci-node": "SimpliVity node",
  external: "not in inventory",
};

export function DcNodeCard({ data, selected }: NodeProps<DcFlowNode>) {
  const n = data.node;
  const external = n.kind === "external";
  const color = external ? "#cbd5e1" : STATUS_COLOR[n.status];
  return (
    <div
      className={`overflow-hidden rounded-md border-2 bg-white px-2.5 py-1.5 text-left text-xs shadow-sm ${
        external ? "border-dashed text-slate-500" : ""
      } ${selected ? "ring-2 ring-sky-500" : ""}`}
      style={{ borderColor: color, width: NODE_W, height: NODE_H }}
      title={[n.label, n.management_ip, ...n.lines].filter(Boolean).join("\n")}
    >
      <Handle type="target" position={Position.Top} className={handle} />
      <div className="flex items-center gap-1.5">
        <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: color }} />
        <span className={`truncate text-sm font-medium ${external ? "" : "text-slate-900"}`}>{n.label}</span>
      </div>
      <div className="flex justify-between gap-2 text-[11px] text-slate-500">
        <span className="truncate font-mono">{n.management_ip ?? ""}</span>
        <span className="shrink-0">{KIND_LABEL[n.kind] || n.device_type}</span>
      </div>
      {n.lines.slice(0, 3).map((line, i) => (
        <div key={i} className="truncate text-slate-600">
          {line}
        </div>
      ))}
      <Handle type="source" position={Position.Bottom} className={handle} />
    </div>
  );
}

const GROUP_STYLE: Record<DcGroup["kind"], string> = {
  cluster: "bg-sky-50/70",
  "hci-cluster": "bg-emerald-50/70",
  fabric: "bg-violet-50/70",
};

export function DcGroupBox({ data, selected, width, height }: NodeProps<DcGroupFlowNode>) {
  const g = data.group;
  const color = STATUS_COLOR[g.status];
  return (
    <div
      className={`rounded-lg border-2 ${GROUP_STYLE[g.kind]} ${selected ? "ring-2 ring-sky-500" : ""}`}
      style={{ borderColor: g.status === "ok" ? "#cbd5e1" : color, width, height }}
    >
      <Handle type="target" position={Position.Top} className={handle} />
      <div className="px-3 pt-1.5">
        <div className="flex items-center gap-1.5 text-sm font-semibold text-slate-800">
          <span className="inline-block h-2 w-2 rounded-full" style={{ background: color }} />
          <span className="truncate">{g.label}</span>
        </div>
        <div className="truncate text-[11px] text-slate-500" title={g.detail ?? undefined}>
          {g.detail}
        </div>
      </div>
      <Handle type="source" position={Position.Bottom} className={handle} />
    </div>
  );
}

export function LaneNode({ data, width, height }: NodeProps<LaneFlowNode>) {
  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50/60" style={{ width, height }}>
      <div className="px-4 pt-3 text-xs font-semibold uppercase tracking-wider text-slate-500">
        {data.label}
        <div className="font-normal normal-case tracking-normal">{data.count} item(s)</div>
      </div>
    </div>
  );
}
