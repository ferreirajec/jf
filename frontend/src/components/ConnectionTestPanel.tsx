import type {
  ConnectionResult,
  ConnectionStep,
  ConnectionTest,
} from "../types/api";
import { formatDate } from "../utils/format";

const PROTOCOL_LABEL: Record<ConnectionResult["protocol"], string> = {
  snmp: "SNMP",
  ssh: "SSH",
  api: "API",
};

/** ✓ passed, ! passed with a warning, ✗ failed. */
export function stepMark(step: ConnectionStep): { mark: string; tone: string } {
  if (!step.ok) return { mark: "✗", tone: "text-red-700" };
  if (step.warning) return { mark: "!", tone: "text-amber-700" };
  return { mark: "✓", tone: "text-green-700" };
}

export function resultTone(result: ConnectionResult): string {
  if (!result.ok) return "border-red-200 bg-red-50";
  if (result.steps.some((s) => s.warning))
    return "border-amber-200 bg-amber-50";
  return "border-green-200 bg-green-50";
}

export function ConnectionTestPanel({
  test,
  error,
  running,
  onClose,
}: {
  test: ConnectionTest | undefined;
  error: Error | null;
  running: boolean;
  onClose: () => void;
}) {
  if (!test && !error && !running) return null;
  return (
    <section
      className="rounded-lg bg-white p-4 shadow"
      data-testid="connection-test"
    >
      <div className="mb-3 flex items-center justify-between">
        <h2 className="font-medium">
          Connection test
          {test && !running && (
            <span className="ml-2 text-sm font-normal text-slate-500">
              {test.ok ? "all passed" : "failed"} · {formatDate(test.tested_at)}
            </span>
          )}
        </h2>
        <button
          type="button"
          onClick={onClose}
          className="text-sm text-slate-500 hover:underline"
        >
          Close
        </button>
      </div>
      {running && (
        <p className="text-sm text-slate-500">
          Testing SNMP, SSH and API… (up to a minute)
        </p>
      )}
      {error && !running && (
        <p role="alert" className="text-sm text-red-600">
          {error.message}
        </p>
      )}
      {test && !running && (
        <div className="grid gap-3 md:grid-cols-3">
          {test.results.map((r) => (
            <div
              key={r.protocol}
              className={`rounded border p-3 text-sm ${resultTone(r)}`}
            >
              <h3 className="mb-2 font-medium">
                {PROTOCOL_LABEL[r.protocol]} {r.ok ? "OK" : "failed"}
                <span className="ml-2 font-normal text-slate-500">
                  {(r.elapsed_ms / 1000).toFixed(1)} s
                </span>
              </h3>
              <ul className="space-y-1">
                {r.steps.map((s) => {
                  const { mark, tone } = stepMark(s);
                  return (
                    <li key={s.name} className="flex gap-2">
                      <span className={`w-3 shrink-0 font-bold ${tone}`}>
                        {mark}
                      </span>
                      <span>
                        <span className="font-medium">{s.name}:</span>{" "}
                        <span className="[overflow-wrap:anywhere]">
                          {s.detail}
                        </span>
                      </span>
                    </li>
                  );
                })}
              </ul>
              {r.hint && (
                <p className="mt-2 border-t border-red-200 pt-2 text-red-800">
                  → {r.hint}
                </p>
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
