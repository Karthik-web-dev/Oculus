import { useCallback, useEffect, useState, type FormEvent } from "react";
import { apiFetch, updateSchedule, type ScheduleSummary } from "@/lib/api";

export function ScheduleManager({ applicationId }: { applicationId: string }) {
  const [items, setItems] = useState<ScheduleSummary[]>([]);
  const [minutes, setMinutes] = useState("60");
  const [timezone, setTimezone] = useState(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editMinutes, setEditMinutes] = useState("60");
  const [editTimezone, setEditTimezone] = useState("UTC");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    const response = await apiFetch(`/schedules?application_id=${encodeURIComponent(applicationId)}`);
    const body = await response.json() as { items?: ScheduleSummary[]; detail?: string };
    if (!response.ok) throw new Error(body.detail || `Schedules could not be loaded (${response.status})`);
    setItems(body.items || []);
  }, [applicationId]);

  useEffect(() => { void refresh().catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Schedules could not be loaded.")); }, [refresh]);

  async function create(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch("/schedules", {
        method: "POST",
        body: JSON.stringify({ application_id: applicationId, interval_seconds: Number(minutes) * 60, timezone }),
      });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail || `Schedule could not be created (${response.status})`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof TypeError ? "Oculus API is unreachable." : reason instanceof Error ? reason.message : "Schedule could not be created.");
    } finally { setBusy(false); }
  }

  async function remove(scheduleId: string) {
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch(`/schedules/${encodeURIComponent(scheduleId)}`, { method: "DELETE" });
      if (!response.ok) {
        const body = await response.json() as { detail?: string };
        throw new Error(body.detail || `Schedule could not be deleted (${response.status})`);
      }
      await refresh();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Schedule could not be deleted."); }
    finally { setBusy(false); }
  }

  function beginEdit(item: ScheduleSummary) {
    setEditingId(item.id);
    setEditMinutes(String(Math.round(item.interval_seconds / 60)));
    setEditTimezone(item.timezone);
    setError("");
  }

  async function saveEdit(event: FormEvent, scheduleId: string) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const response = await updateSchedule(scheduleId, {
        interval_seconds: Number(editMinutes) * 60,
        timezone: editTimezone,
      });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail || `Schedule could not be updated (${response.status})`);
      setEditingId(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof TypeError ? "Oculus API is unreachable." : reason instanceof Error ? reason.message : "Schedule could not be updated.");
    } finally { setBusy(false); }
  }

  async function toggle(item: ScheduleSummary) {
    setBusy(true);
    setError("");
    try {
      const response = await updateSchedule(item.id, { enabled: !item.enabled });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail || `Schedule could not be updated (${response.status})`);
      await refresh();
    } catch (reason) {
      setError(reason instanceof TypeError ? "Oculus API is unreachable." : reason instanceof Error ? reason.message : "Schedule could not be updated.");
    } finally { setBusy(false); }
  }

  return <section className="product-deployments" aria-label="Recurring QA schedule">
    <h3>Recurring QA</h3>
    {error && <p className="notice error" role="alert">{error}</p>}
    {items.length === 0 ? <p className="panel-empty">No recurring runs scheduled.</p> : <ul>{items.map((item) => <li key={item.id}>
      <strong>Every {Math.round(item.interval_seconds / 60)} minutes</strong>
      <small>{item.enabled ? "Active" : "Paused"} · {item.timezone} · next {new Date(item.next_run_at).toLocaleString()}</small>
      <div className="action-row">
        <button className="btn btn-light btn-sm" type="button" disabled={busy} onClick={() => void toggle(item)}>{item.enabled ? "Pause" : "Resume"}</button>
        <button className="btn btn-light btn-sm" type="button" disabled={busy} onClick={() => beginEdit(item)}>Edit</button>
        <button className="btn btn-light btn-sm" type="button" disabled={busy} onClick={() => void remove(item.id)}>Remove</button>
      </div>
      {editingId === item.id && <form className="product-form" onSubmit={(event) => void saveEdit(event, item.id)}>
        <label htmlFor={`edit-schedule-minutes-${item.id}`}>Interval in minutes</label>
        <input id={`edit-schedule-minutes-${item.id}`} type="number" min={1} max={43200} required value={editMinutes} onChange={(event) => setEditMinutes(event.target.value)} />
        <label htmlFor={`edit-schedule-timezone-${item.id}`}>Time zone</label>
        <input id={`edit-schedule-timezone-${item.id}`} required maxLength={80} value={editTimezone} onChange={(event) => setEditTimezone(event.target.value)} />
        <div className="action-row">
          <button className="btn btn-primary" type="submit" disabled={busy}>{busy ? "Saving…" : "Save changes"}</button>
          <button className="btn btn-light" type="button" disabled={busy} onClick={() => setEditingId(null)}>Cancel</button>
        </div>
      </form>}
    </li>)}</ul>}
    <form className="product-form" onSubmit={(event) => void create(event)}>
      <label htmlFor={`schedule-minutes-${applicationId}`}>Interval in minutes</label>
      <input id={`schedule-minutes-${applicationId}`} type="number" min={1} max={43200} required value={minutes} onChange={(event) => setMinutes(event.target.value)} />
      <label htmlFor={`schedule-timezone-${applicationId}`}>Time zone</label>
      <input id={`schedule-timezone-${applicationId}`} required maxLength={80} value={timezone} onChange={(event) => setTimezone(event.target.value)} />
      <button className="btn btn-primary" type="submit" disabled={busy}>{busy ? "Saving…" : "Schedule runs"}</button>
    </form>
  </section>;
}
