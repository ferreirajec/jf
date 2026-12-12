import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import {
  ALERT_CATEGORIES,
  type AlertCategory,
  type AlertSeverity,
  type ChannelKind,
  type ChannelWrite,
  type NotificationChannel,
  type WebhookFormat,
} from "../types/api";
import { CATEGORY_LABELS } from "../utils/alerts";
import { formatDate } from "../utils/format";

interface FormState {
  name: string;
  kind: ChannelKind;
  recipients: string;
  webhook_format: WebhookFormat;
  webhook_url: string;
  min_severity: AlertSeverity;
  categories: AlertCategory[];
  notify_resolved: boolean;
  enabled: boolean;
}

const EMPTY: FormState = {
  name: "",
  kind: "email",
  recipients: "",
  webhook_format: "teams",
  webhook_url: "",
  min_severity: "warning",
  categories: [],
  notify_resolved: true,
  enabled: true,
};

const FORMAT_LABELS: Record<WebhookFormat, string> = {
  teams: "Microsoft Teams (workflow webhook)",
  slack: "Slack / Mattermost",
  generic: "Generic JSON",
};

function fromChannel(c: NotificationChannel): FormState {
  return {
    name: c.name,
    kind: c.kind,
    recipients: c.recipients.join(", "),
    webhook_format: c.webhook_format ?? "generic",
    webhook_url: "",
    min_severity: c.min_severity,
    categories: c.categories,
    notify_resolved: c.notify_resolved,
    enabled: c.enabled,
  };
}

function toBody(f: FormState, creating: boolean): ChannelWrite {
  const body: ChannelWrite = {
    name: f.name,
    min_severity: f.min_severity,
    categories: f.categories,
    notify_resolved: f.notify_resolved,
    enabled: f.enabled,
  };
  if (creating) body.kind = f.kind;
  if (f.kind === "email") body.recipients = f.recipients.split(/[\s,;]+/).filter(Boolean);
  else {
    body.webhook_format = f.webhook_format;
    if (f.webhook_url) body.webhook_url = f.webhook_url;
  }
  return body;
}

export function NotificationsPage() {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY);
  const [tested, setTested] = useState<Record<number, string>>({});
  const channels = useQuery({ queryKey: ["notification-channels"], queryFn: api.listChannels, retry: false });
  const refresh = () => qc.invalidateQueries({ queryKey: ["notification-channels"] });
  const save = useMutation({
    mutationFn: () =>
      editing === "new" ? api.createChannel(toBody(form, true)) : api.updateChannel(editing as number, toBody(form, false)),
    onSuccess: () => {
      setEditing(null);
      refresh();
    },
  });
  const remove = useMutation({ mutationFn: api.deleteChannel, onSuccess: refresh });
  const test = useMutation({
    mutationFn: api.testChannel,
    onSuccess: (r, id) => {
      setTested((t) => ({ ...t, [id]: r.ok ? "Test sent" : `Failed: ${r.error}` }));
      refresh();
    },
  });
  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm((f) => ({ ...f, [key]: value }));

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between">
        <div>
          <Link to="/alerts" className="text-sm text-slate-500 hover:underline">
            ← Alerts
          </Link>
          <h1 className="text-xl font-semibold">Notification channels</h1>
          <p className="text-sm text-slate-500">
            New, worse and resolved alerts are sent to each channel that wants them, in one message per check. E-mail uses
            the SMTP server of the settings (SMTP_HOST); webhook URLs are stored encrypted and never shown again.
          </p>
        </div>
        {editing === null && (
          <button
            type="button"
            onClick={() => {
              setForm(EMPTY);
              save.reset();
              setEditing("new");
            }}
            className="shrink-0 rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700"
          >
            Add channel
          </button>
        )}
      </div>

      {editing !== null && (
        <form
          className="space-y-3 rounded-lg bg-white p-4 shadow"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <h2 className="font-medium">{editing === "new" ? "New channel" : `Edit ${form.name}`}</h2>
          <div className="grid grid-cols-3 gap-4 text-sm">
            <label className="block">
              Name
              <input required value={form.name} onChange={(e) => set("name", e.target.value)} className="mt-1 w-full rounded border border-slate-300 px-2 py-1" />
            </label>
            <label className="block">
              Type
              <select
                value={form.kind}
                disabled={editing !== "new"}
                onChange={(e) => set("kind", e.target.value as ChannelKind)}
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1 disabled:bg-slate-100"
              >
                <option value="email">E-mail</option>
                <option value="webhook">Webhook (Teams, Slack, other)</option>
              </select>
            </label>
            <label className="block">
              Minimum severity
              <select
                value={form.min_severity}
                onChange={(e) => set("min_severity", e.target.value as AlertSeverity)}
                className="mt-1 w-full rounded border border-slate-300 px-2 py-1"
              >
                <option value="info">info (everything)</option>
                <option value="warning">warning</option>
                <option value="critical">critical only</option>
              </select>
            </label>
            {form.kind === "email" ? (
              <label className="col-span-3 block">
                Recipients
                <input
                  value={form.recipients}
                  onChange={(e) => set("recipients", e.target.value)}
                  placeholder="noc@example.com, oncall@example.com"
                  className="mt-1 w-full rounded border border-slate-300 px-2 py-1"
                />
              </label>
            ) : (
              <>
                <label className="block">
                  Format
                  <select
                    value={form.webhook_format}
                    onChange={(e) => set("webhook_format", e.target.value as WebhookFormat)}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1"
                  >
                    {(Object.keys(FORMAT_LABELS) as WebhookFormat[]).map((f) => (
                      <option key={f} value={f}>
                        {FORMAT_LABELS[f]}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="col-span-2 block">
                  Webhook URL
                  <input
                    type="url"
                    required={editing === "new"}
                    value={form.webhook_url}
                    onChange={(e) => set("webhook_url", e.target.value)}
                    placeholder={editing === "new" ? "https://…" : "unchanged (stored encrypted)"}
                    className="mt-1 w-full rounded border border-slate-300 px-2 py-1"
                  />
                </label>
              </>
            )}
          </div>
          <fieldset className="text-sm">
            <legend className="mb-1">Categories (none ticked: all)</legend>
            <div className="flex flex-wrap gap-4">
              {ALERT_CATEGORIES.map((c) => (
                <label key={c} className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={form.categories.includes(c)}
                    onChange={(e) =>
                      set("categories", e.target.checked ? [...form.categories, c] : form.categories.filter((x) => x !== c))
                    }
                  />
                  {CATEGORY_LABELS[c]}
                </label>
              ))}
            </div>
          </fieldset>
          <div className="flex gap-6 text-sm">
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={form.notify_resolved} onChange={(e) => set("notify_resolved", e.target.checked)} />
              Also send when an alert resolves
            </label>
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={form.enabled} onChange={(e) => set("enabled", e.target.checked)} />
              Enabled
            </label>
          </div>
          {save.error && (
            <p role="alert" className="text-sm text-red-600">
              {save.error.message}
            </p>
          )}
          <div className="flex gap-2">
            <button type="submit" disabled={save.isPending} className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700">
              Save channel
            </button>
            <button type="button" onClick={() => setEditing(null)} className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100">
              Cancel
            </button>
          </div>
        </form>
      )}

      <section className="rounded-lg bg-white p-4 shadow">
        {channels.error && <p className="text-sm text-red-600">{channels.error.message}</p>}
        {channels.data?.length === 0 && (
          <p className="py-6 text-center text-sm text-slate-500">No channels yet: alerts are only shown here, in the app.</p>
        )}
        {!!channels.data?.length && (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="py-2">Channel</th>
                <th className="py-2">Sends</th>
                <th className="py-2">Last message</th>
                <th className="w-56 py-2" />
              </tr>
            </thead>
            <tbody>
              {channels.data.map((c) => (
                <tr key={c.id} className="border-t align-top">
                  <td className="py-2">
                    <div className="font-medium">
                      {c.name} {!c.enabled && <span className="text-xs font-normal text-slate-500">(disabled)</span>}
                    </div>
                    <div className="text-slate-600">
                      {c.kind === "email"
                        ? `E-mail to ${c.recipients.join(", ")}`
                        : `${FORMAT_LABELS[c.webhook_format ?? "generic"]} → ${c.webhook_host ?? "?"}`}
                    </div>
                  </td>
                  <td className="py-2 text-slate-600">
                    {c.min_severity === "info" ? "all severities" : `${c.min_severity} and above`};{" "}
                    {c.categories.length ? c.categories.map((x) => CATEGORY_LABELS[x]).join(", ") : "all categories"}
                    {c.notify_resolved ? "; resolved too" : ""}
                  </td>
                  <td className="py-2 text-slate-600">
                    {c.last_error ? (
                      <span className="text-red-700">{c.last_error}</span>
                    ) : c.last_sent_at ? (
                      formatDate(c.last_sent_at)
                    ) : (
                      "never"
                    )}
                    {tested[c.id] && <div className="text-xs text-slate-500">{tested[c.id]}</div>}
                  </td>
                  <td className="py-2 text-right">
                    <button
                      type="button"
                      onClick={() => test.mutate(c.id)}
                      className="rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100"
                    >
                      Send test
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setForm(fromChannel(c));
                        save.reset();
                        setEditing(c.id);
                      }}
                      className="ml-1 rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100"
                    >
                      Edit
                    </button>
                    <button
                      type="button"
                      onClick={() => window.confirm(`Delete the channel ${c.name}?`) && remove.mutate(c.id)}
                      className="ml-1 rounded border border-red-300 px-2 py-0.5 text-xs text-red-700 hover:bg-red-50"
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
