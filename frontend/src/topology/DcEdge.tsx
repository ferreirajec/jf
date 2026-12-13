import { BaseEdge, EdgeLabelRenderer, getBezierPath, Position, type Edge, type EdgeProps } from "@xyflow/react";

export type DcFlowEdge = Edge<
  {
    sourceShift: number;
    targetShift: number;
    sourceRank?: number;
    targetRank?: number;
    label?: string;
    ends?: [string | null, string | null];
  },
  "dcedge"
>;

const STEP: Record<Position, [number, number]> = {
  [Position.Top]: [0, -1],
  [Position.Bottom]: [0, 1],
  [Position.Left]: [-1, 0],
  [Position.Right]: [1, 0],
};

/** A point on the cubic bezier React Flow draws between two handles (curvature 0.25). */
export function pointAt(
  t: number,
  s: { x: number; y: number; pos: Position },
  e: { x: number; y: number; pos: Position },
): { x: number; y: number } {
  const control = (from: { x: number; y: number; pos: Position }, to: { x: number; y: number }) => {
    const [dx, dy] = STEP[from.pos];
    const distance = dx !== 0 ? (to.x - from.x) * dx : (to.y - from.y) * dy;
    const k = distance >= 0 ? 0.5 * distance : 0.25 * 25 * Math.sqrt(-distance);
    return { x: from.x + dx * k, y: from.y + dy * k };
  };
  const c1 = control(s, e);
  const c2 = control(e, s);
  const u = 1 - t;
  const f = (a: number, b: number, c: number, d: number) =>
    u * u * u * a + 3 * u * u * t * b + 3 * u * t * t * c + t * t * t * d;
  return { x: f(s.x, c1.x, c2.x, e.x), y: f(s.y, c1.y, c2.y, e.y) };
}

function Tag({ x, y, text, strong }: { x: number; y: number; text: string; strong?: boolean }) {
  return (
    <div
      className={`nodrag nopan pointer-events-none absolute whitespace-nowrap rounded px-1 text-[10px] ${
        strong ? "bg-white/90 font-mono text-slate-700 ring-1 ring-slate-200" : "bg-slate-50/90 text-slate-600"
      }`}
      style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}
    >
      {text}
    </div>
  );
}

/**
 * A bezier edge whose ends are moved sideways along the box (sourceShift, targetShift), so
 * that the cables of a box leave it side by side, like ports, instead of from one point.
 * With `ends`, each port's name sits by its own end of the cable.
 */
export function DcEdgeLine({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  style,
}: EdgeProps<DcFlowEdge>) {
  const s = {
    x: sourceX + (data?.sourceShift ?? 0),
    y: sourceY,
    pos: sourcePosition,
  };
  const t = {
    x: targetX + (data?.targetShift ?? 0),
    y: targetY,
    pos: targetPosition,
  };
  const [path, labelX, labelY] = getBezierPath({
    sourceX: s.x,
    sourceY: s.y,
    targetX: t.x,
    targetY: t.y,
    sourcePosition,
    targetPosition,
  });
  const [a, b] = data?.ends ?? [null, null];
  // Port names of neighbouring cables at different heights, so that they do not overlap.
  const near = pointAt(0.1 + ((data?.sourceRank ?? 0) % 3) * 0.12, s, t);
  const far = pointAt(0.9 - ((data?.targetRank ?? 0) % 3) * 0.12, s, t);
  return (
    <>
      <BaseEdge id={id} path={path} style={style} interactionWidth={14} />
      <EdgeLabelRenderer>
        {data?.label && <Tag x={labelX} y={labelY} text={data.label} />}
        {a && <Tag x={near.x} y={near.y} text={a} strong />}
        {b && <Tag x={far.x} y={far.y} text={b} strong />}
      </EdgeLabelRenderer>
    </>
  );
}
