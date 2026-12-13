import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { Field, inputClass } from "../components/Field";
import { api } from "../services/api";
import type { Role, User, UserCreate } from "../types/api";
import { formatDate } from "../utils/format";
import { passwordHint, ROLES } from "../utils/roles";

const EMPTY: UserCreate = { username: "", full_name: "", password: "", role: "viewer", must_change_password: true };

function UserRow({ u, self, onError }: { u: User; self: boolean; onError: (message: string | null) => void }) {
  const qc = useQueryClient();
  const done = () => {
    onError(null);
    qc.invalidateQueries({ queryKey: ["users"] });
  };
  const fail = (e: Error) => onError(`${u.username}: ${e.message}`);
  const update = useMutation({ mutationFn: (body: Parameters<typeof api.updateUser>[1]) => api.updateUser(u.id, body), onSuccess: done, onError: fail });
  const reset = useMutation({ mutationFn: (password: string) => api.resetPassword(u.id, password), onSuccess: done, onError: fail });
  const unlock = useMutation({ mutationFn: () => api.unlockUser(u.id), onSuccess: done, onError: fail });
  const signOut = useMutation({ mutationFn: () => api.signOutUser(u.id), onSuccess: done, onError: fail });
  const button = "rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100";

  return (
    <tr className={`border-t align-top ${u.is_active ? "" : "text-slate-400"}`} data-testid={`user-${u.username}`}>
      <td className="px-3 py-2">
        <div className="font-medium">
          {u.username}
          {self && <span className="ml-1 text-xs text-slate-500">(you)</span>}
        </div>
        <div className="text-xs text-slate-500">{u.full_name}</div>
      </td>
      <td className="px-3 py-2">
        <select
          aria-label={`Role of ${u.username}`}
          className="rounded border px-1 py-0.5"
          value={u.role}
          onChange={(e) =>
            confirm(`Change the role of ${u.username}? Their sessions end; they log in again.`) &&
            update.mutate({ role: e.target.value as Role })
          }
        >
          {ROLES.map((r) => (
            <option key={r.value} value={r.value}>
              {r.label}
            </option>
          ))}
        </select>
      </td>
      <td className="px-3 py-2">
        {!u.is_active ? (
          <span className="rounded bg-slate-200 px-2 py-0.5 text-xs text-slate-700">disabled</span>
        ) : u.locked_until ? (
          <span className="rounded bg-red-100 px-2 py-0.5 text-xs text-red-800" title={`until ${formatDate(u.locked_until)}`}>
            locked
          </span>
        ) : (
          <span className="rounded bg-green-100 px-2 py-0.5 text-xs text-green-800">active</span>
        )}
        {u.must_change_password && <div className="mt-1 text-xs text-amber-700">must change password</div>}
      </td>
      <td className="px-3 py-2 text-xs">{formatDate(u.last_login_at)}</td>
      <td className="px-3 py-2 text-xs">{formatDate(u.password_changed_at)}</td>
      <td className="space-x-1 px-3 py-2 text-right">
        {u.locked_until && (
          <button type="button" className={button} onClick={() => unlock.mutate()}>
            Unlock
          </button>
        )}
        <button
          type="button"
          className={button}
          onClick={() => {
            const password = prompt(
              `Temporary password for ${u.username} (at least 12 characters). They must change it at the next login; their sessions end now.`,
            );
            if (password) reset.mutate(password);
          }}
        >
          Reset password
        </button>
        {!self && (
          <button
            type="button"
            className={button}
            onClick={() => confirm(`Sign ${u.username} out everywhere?`) && signOut.mutate()}
          >
            Sign out
          </button>
        )}
        {!self && (
          <button
            type="button"
            className={`${button} ${u.is_active ? "text-red-700" : ""}`}
            onClick={() =>
              u.is_active
                ? confirm(`Disable ${u.username}? They are signed out and cannot log in.`) &&
                  update.mutate({ is_active: false })
                : update.mutate({ is_active: true })
            }
          >
            {u.is_active ? "Disable" : "Enable"}
          </button>
        )}
      </td>
    </tr>
  );
}

export function UsersPage() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const users = useQuery({ queryKey: ["users"], queryFn: api.listUsers, enabled: me.data?.role === "admin" });
  const [form, setForm] = useState<UserCreate>(EMPTY);
  const [showForm, setShowForm] = useState(false);
  const [rowError, setRowError] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: () => api.createUser({ ...form, full_name: form.full_name || undefined }),
    onSuccess: () => {
      setForm(EMPTY);
      setShowForm(false);
      qc.invalidateQueries({ queryKey: ["users"] });
    },
  });

  if (me.data && me.data.role !== "admin") return <p className="text-sm text-slate-500">Only administrators manage users.</p>;
  const hint = passwordHint(form.password, form.username);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!hint) create.mutate();
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between">
        <div>
          <h1 className="text-xl font-semibold">Users</h1>
          <p className="text-sm text-slate-500">
            Local accounts. Users are disabled rather than deleted, so the audit trail keeps their name. After
            repeated failed logins an account is locked for a while; unlock it here. Changing a role, disabling or resetting
            a password ends the user&apos;s sessions.
          </p>
        </div>
        <button
          onClick={() => setShowForm((v) => !v)}
          className="shrink-0 whitespace-nowrap rounded bg-slate-900 px-3 py-1 text-sm text-white hover:bg-slate-700"
        >
          {showForm ? "Cancel" : "Add user"}
        </button>
      </div>

      {showForm && (
        <form onSubmit={onSubmit} className="space-y-3 rounded-lg bg-white p-4 shadow">
          <div className="grid grid-cols-3 gap-3">
            <Field label="Username" hint="Letters, digits, . _ -">
              <input
                className={inputClass}
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.target.value })}
                pattern="[a-zA-Z0-9_.\-]{3,64}"
                required
                autoComplete="off"
              />
            </Field>
            <Field label="Full name">
              <input
                className={inputClass}
                value={form.full_name}
                onChange={(e) => setForm({ ...form, full_name: e.target.value })}
              />
            </Field>
            <Field label="Role" hint={ROLES.find((r) => r.value === form.role)?.description}>
              <select
                className={inputClass}
                value={form.role}
                onChange={(e) => setForm({ ...form, role: e.target.value as Role })}
              >
                {ROLES.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <div className="grid grid-cols-3 gap-3">
            <Field label="Password" hint={hint ?? "At least 12 characters, without the username"}>
              <input
                type="password"
                className={inputClass}
                value={form.password}
                onChange={(e) => setForm({ ...form, password: e.target.value })}
                required
                autoComplete="new-password"
              />
            </Field>
            <label className="col-span-2 flex items-center gap-2 pt-6 text-sm">
              <input
                type="checkbox"
                checked={form.must_change_password}
                onChange={(e) => setForm({ ...form, must_change_password: e.target.checked })}
              />
              Temporary: the user sets their own password at the first login (untick for service accounts)
            </label>
          </div>
          <div className="flex items-center justify-end gap-3">
            {create.error && <p role="alert" className="text-sm text-red-600">{create.error.message}</p>}
            <button
              disabled={create.isPending || !!hint}
              className="rounded bg-emerald-700 px-3 py-1 text-sm text-white hover:bg-emerald-600 disabled:opacity-50"
            >
              Save
            </button>
          </div>
        </form>
      )}

      {rowError && <p role="alert" className="text-sm text-red-600">{rowError}</p>}
      {users.error && <p className="text-sm text-red-600">{users.error.message}</p>}
      <table className="w-full overflow-hidden rounded-lg bg-white text-sm shadow">
        <thead className="bg-slate-100 text-left">
          <tr>
            {["User", "Role", "State", "Last login", "Password changed", ""].map((h) => (
              <th key={h} className="px-3 py-2 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {users.data?.map((u) => (
            <UserRow key={u.id} u={u} self={u.id === me.data?.id} onError={setRowError} />
          ))}
        </tbody>
      </table>
    </div>
  );
}
