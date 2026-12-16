import { useMutation } from "@tanstack/react-query";
import { api } from "../services/api";
import { connectionSummary, METHOD_LABEL } from "../utils/connection";

/** "Test connection": checks SNMP, SSH and the API with the device's credentials, step by
 * step, without running a discovery. */
export function ConnectionTestPanel({ deviceId, disabled }: { deviceId: number; disabled: boolean }) {
  const test = useMutation({ mutationFn: () => api.testConnection(deviceId) });

  return (
    <div className="mt-4 border-t pt-4 text-sm" data-testid="connection-test">
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={() => test.mutate()}
          disabled={disabled || test.isPending}
          title={disabled ? "Assign an SNMP, SSH or API credential first" : undefined}
          className="rounded border border-slate-300 px-3 py-1.5 hover:bg-slate-100 disabled:opacity-50"
        >
          {test.isPending ? "Testing…" : "Test connection"}
        </button>
        <span className="text-slate-500">
          Checks each configured method with its credential (port, handshake, login). Nothing is stored.
        </span>
      </div>
      {test.error && (
        <p role="alert" className="mt-2 text-red-600">
          {test.error.message}
        </p>
      )}
      {test.data && (
        <ul className="mt-3 space-y-3">
          {test.data.map((r) => (
            <li key={r.method} className="rounded border px-3 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`rounded px-2 py-0.5 text-xs font-medium ${
                    r.ok ? "bg-green-100 text-green-800" : "bg-red-100 text-red-800"
                  }`}
                >
                  {METHOD_LABEL[r.method]} {r.ok ? "OK" : "failed"}
                </span>
                <span className="font-mono text-slate-600">{r.target}</span>
                <span className="text-slate-500">
                  · {r.credential} · {(r.duration_ms / 1000).toFixed(1)} s
                </span>
              </div>
              <p className={`mt-1 ${r.ok ? "text-slate-700" : "text-red-700"}`}>{connectionSummary(r)}</p>
              {r.steps.length > 1 && (
                <ol className="mt-1 space-y-0.5 text-xs text-slate-600">
                  {r.steps.map((s, i) => (
                    <li key={i}>
                      <span className={s.ok ? "text-green-700" : "text-red-700"}>{s.ok ? "✓" : "✗"}</span> {s.name}:{" "}
                      <span className="break-all">{s.detail}</span>
                    </li>
                  ))}
                </ol>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
