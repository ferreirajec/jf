import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Field, inputClass } from "../components/Field";
import { api } from "../services/api";
import { useAuth } from "../store/auth";
import { formatDate } from "../utils/format";
import { passwordHint, ROLES } from "../utils/roles";

export function AccountPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const setTokens = useAuth((s) => s.setTokens);
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [done, setDone] = useState(false);

  const change = useMutation({
    mutationFn: () => api.changePassword(current, next),
    onSuccess: async (tokens) => {
      const forced = me.data?.must_change_password;
      setTokens(tokens); // the old tokens stopped working
      setCurrent("");
      setNext("");
      setAgain("");
      setDone(true);
      await qc.invalidateQueries();
      if (forced) navigate("/devices");
    },
  });

  const u = me.data;
  if (!u) return <p className="text-slate-500">Loading…</p>;
  const hint = passwordHint(next, u.username);
  const mismatch = again && next !== again ? "The two new passwords differ" : null;

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!hint && !mismatch) change.mutate();
  }

  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-xl font-semibold">My account</h1>
      {u.must_change_password && (
        <p role="alert" className="rounded bg-amber-100 p-3 text-sm text-amber-900">
          Set your own password to continue: the current one was given to you by an administrator (or comes from the
          installation).
        </p>
      )}
      <section className="rounded-lg bg-white p-4 shadow">
        <dl className="grid grid-cols-2 gap-3 text-sm">
          <div>
            <dt className="text-slate-500">Username</dt>
            <dd>{u.username}</dd>
          </div>
          <div>
            <dt className="text-slate-500">Name</dt>
            <dd>{u.full_name ?? "—"}</dd>
          </div>
          <div>
            <dt className="text-slate-500">Role</dt>
            <dd>
              {ROLES.find((r) => r.value === u.role)?.label ?? u.role}{" "}
              <span className="text-slate-500">— {ROLES.find((r) => r.value === u.role)?.description}</span>
            </dd>
          </div>
          <div>
            <dt className="text-slate-500">Password changed</dt>
            <dd>{formatDate(u.password_changed_at)}</dd>
          </div>
        </dl>
      </section>

      <form onSubmit={onSubmit} className="space-y-3 rounded-lg bg-white p-4 shadow">
        <h2 className="font-medium">Change password</h2>
        <p className="text-sm text-slate-500">
          At least 12 characters, without your username, and not a common word. A sentence works well. Your other sessions
          (other browsers, scripts) are signed out.
        </p>
        <Field label="Current password">
          <input
            type="password"
            className={inputClass}
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
            autoComplete="current-password"
            required
          />
        </Field>
        <Field label="New password" hint={hint ?? undefined}>
          <input
            type="password"
            className={inputClass}
            value={next}
            onChange={(e) => setNext(e.target.value)}
            autoComplete="new-password"
            required
          />
        </Field>
        <Field label="New password again" hint={mismatch ?? undefined}>
          <input
            type="password"
            className={inputClass}
            value={again}
            onChange={(e) => setAgain(e.target.value)}
            autoComplete="new-password"
            required
          />
        </Field>
        <div className="flex items-center justify-end gap-3">
          {change.error && <p role="alert" className="text-sm text-red-600">{change.error.message}</p>}
          {done && !change.error && (
            <p role="status" className="text-sm text-green-700">
              Password changed.
            </p>
          )}
          <button
            disabled={change.isPending || !!hint || !!mismatch}
            className="rounded bg-emerald-700 px-3 py-1 text-sm text-white hover:bg-emerald-600 disabled:opacity-50"
          >
            Change password
          </button>
        </div>
      </form>
    </div>
  );
}
