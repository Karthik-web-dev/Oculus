import { useEffect, useState } from "react";
import { apiFetch, oculusApiUrl } from "@/lib/api";
import type { RunTone } from "@/lib/run-model";
import { StatusPill } from "@/components/ui/status";

interface BugOccurrence { run_id: string; report_id: string; evidence_path: string; observed_at: string }
interface BugEvent { event_type: string; old_status?: string | null; new_status?: string | null; run_id?: string | null; created_at: string }
interface BugVerification { id: string; status: string; deployment_id?: string | null; run_id?: string | null; repro_path?: string | null; output_tail: string; started_at: string; finished_at?: string | null }
interface PersistentBug {
  id: string; application_id: string; fingerprint_version: number; status: string; severity: string;
  title: string; category: string; oracle_id?: string | null; expected: string; actual: string;
  affected_paths: string[]; first_detected_at: string; last_detected_at: string;
  last_verified_at?: string | null; occurrence_count: number; occurrences: BugOccurrence[]; timeline: BugEvent[]; verifications?: BugVerification[];
}

function tone(status: string): RunTone {
  if (status === "RESOLVED" || status === "ARCHIVED") return "lime";
  if (status === "PENDING_VERIFICATION") return "amber";
  return "coral";
}

export function BugsScreen() {
  const [items, setItems] = useState<PersistentBug[]>([]);
  const [selected, setSelected] = useState<PersistentBug | null>(null);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [updating, setUpdating] = useState(false);
  const [verifying, setVerifying] = useState(false);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const query = status ? `?status=${encodeURIComponent(status)}` : "";
        const response = await apiFetch(`/bugs${query}`);
        const body = await response.json() as { items?: PersistentBug[]; detail?: string };
        if (!response.ok) throw new Error(body.detail || `Bug history is unavailable (${response.status}).`);
        if (active) { setItems(body.items ?? []); setError(""); }
      } catch (reason) {
        if (active) setError(reason instanceof TypeError ? `Can't reach the Oculus API at ${oculusApiUrl}.` : reason instanceof Error ? reason.message : "Bug history is unavailable.");
      } finally {
        if (active) setLoaded(true);
      }
    }
    setLoaded(false);
    void load();
    return () => { active = false; };
  }, [status]);

  useEffect(() => {
    if (!selected) return;
    const updated = items.find((item) => item.id === selected.id);
    if (updated) setSelected(updated);
  }, [items, selected]);

  async function updateStatus(nextStatus: string) {
    if (!selected || !nextStatus) return;
    setUpdating(true);
    setError("");
    try {
      const response = await apiFetch(`/bugs/${encodeURIComponent(selected.id)}/status`, {
        method: "PATCH", body: JSON.stringify({ status: nextStatus }),
      });
      const body = await response.json() as PersistentBug | { detail?: string };
      if (!response.ok) throw new Error("detail" in body ? body.detail || `Update failed (${response.status})` : `Update failed (${response.status})`);
      const updated = body as PersistentBug;
      setSelected(updated);
      setItems((current) => current.map((item) => item.id === updated.id ? updated : item));
    } catch (reason) {
      setError(reason instanceof TypeError ? `Can't reach the Oculus API at ${oculusApiUrl}.` : reason instanceof Error ? reason.message : "Bug status could not be updated.");
    } finally {
      setUpdating(false);
    }
  }

  async function verifyFix() {
    if (!selected) return;
    setVerifying(true);
    setError("");
    try {
      const deploymentResponse = await apiFetch(`/applications/${encodeURIComponent(selected.application_id)}/deployments`);
      const deploymentBody = await deploymentResponse.json() as { items?: { id: string }[]; detail?: string };
      if (!deploymentResponse.ok) throw new Error(deploymentBody.detail || "Deployment history is unavailable.");
      const deploymentId = deploymentBody.items?.[0]?.id;
      if (!deploymentId) throw new Error("Record a deployment before verifying this fix.");
      const response = await apiFetch(`/bugs/${encodeURIComponent(selected.id)}/verify`, {
        method: "POST", body: JSON.stringify({ deployment_id: deploymentId }),
      });
      const body = await response.json() as PersistentBug | { detail?: string };
      if (!response.ok) throw new Error("detail" in body ? body.detail || `Verification failed (${response.status})` : `Verification failed (${response.status})`);
      const updated = body as PersistentBug;
      setSelected(updated);
      setItems((current) => current.map((item) => item.id === updated.id ? updated : item));
    } catch (reason) {
      setError(reason instanceof TypeError ? `Can't reach the Oculus API at ${oculusApiUrl}.` : reason instanceof Error ? reason.message : "Fix verification could not run.");
    } finally { setVerifying(false); }
  }

  return (
    <section className="product-screen">
      <header className="screen-head"><div><h1>Bug history</h1><p>Confirmed findings grouped across runs, with evidence references and an audit timeline.</p></div>
        <label className="bug-filter">Status <select value={status} onChange={(event) => setStatus(event.target.value)}><option value="">All active and historical</option><option>OPEN</option><option>REOPENED</option><option>IN_PROGRESS</option><option>PENDING_VERIFICATION</option><option>RESOLVED</option><option>ARCHIVED</option></select></label>
      </header>
      {error && <div className="notice error" role="alert"><p>{error}</p></div>}
      <div className="bug-layout">
        <div className="panel bug-list-panel">
          {!loaded ? <p className="panel-empty">Loading bug history…</p> : items.length === 0 ? <p className="panel-empty">No persistent bugs recorded for this filter.</p> : (
            <ul className="bug-list">{items.map((bug) => <li key={bug.id}>
              <button type="button" aria-pressed={selected?.id === bug.id} onClick={() => setSelected(bug)}>
                <span className="bug-meta"><b>{bug.severity}</b><small>{bug.occurrence_count} {bug.occurrence_count === 1 ? "occurrence" : "occurrences"}</small></span>
                <strong>{bug.title}</strong><small>{bug.affected_paths.join(", ") || "Application-wide"}</small>
                <StatusPill tone={tone(bug.status)} label={bug.status.replaceAll("_", " ")} />
              </button>
            </li>)}</ul>
          )}
        </div>
        {selected && <article className="panel bug-detail">
          <div className="bug-detail-head"><div><small>{selected.category}{selected.oracle_id ? ` · ${selected.oracle_id}` : ""}</small><h2>{selected.title}</h2></div><StatusPill tone={tone(selected.status)} label={selected.status.replaceAll("_", " ")} /></div>
          {selected.status !== "RESOLVED" && <label className="bug-filter">Triage status <select aria-label="Update bug triage status" value="" disabled={updating} onChange={(event) => void updateStatus(event.target.value)}>
            <option value="" disabled>{updating ? "Saving…" : "Update status"}</option><option value="OPEN">Open</option><option value="IN_PROGRESS">In progress</option><option value="PENDING_VERIFICATION">Pending verification</option><option value="ARCHIVED">Archive</option>
          </select></label>}
          <button className="btn btn-primary" type="button" disabled={verifying} onClick={() => void verifyFix()}>{verifying ? "Verifying…" : "Verify fix on latest deployment"}</button>
          <dl><dt>Expected</dt><dd>{selected.expected}</dd><dt>Observed</dt><dd>{selected.actual}</dd><dt>First detected</dt><dd>{new Date(selected.first_detected_at).toLocaleString()}</dd><dt>Last detected</dt><dd>{new Date(selected.last_detected_at).toLocaleString()}</dd><dt>Last verified</dt><dd>{selected.last_verified_at ? new Date(selected.last_verified_at).toLocaleString() : "Not verified"}</dd></dl>
          <h3>Occurrences</h3>
          <ul className="bug-occurrences">{selected.occurrences.map((occurrence) => <li key={`${occurrence.run_id}-${occurrence.report_id}`}><a href={`/dashboard?run=${encodeURIComponent(occurrence.run_id)}`}>Run {occurrence.run_id.slice(0, 8)}</a><time>{new Date(occurrence.observed_at).toLocaleString()}</time><code>{occurrence.evidence_path}</code></li>)}</ul>
          <h3>Timeline</h3>
          <ol className="bug-timeline">{selected.timeline.map((event, index) => <li key={`${event.event_type}-${event.created_at}-${index}`}><strong>{event.event_type.replaceAll("_", " ")}</strong><time>{new Date(event.created_at).toLocaleString()}</time>{event.run_id && <small>Run {event.run_id.slice(0, 8)}</small>}</li>)}</ol>
          <h3>Fix verification evidence</h3>
          {!selected.verifications?.length ? <p className="panel-empty">No verification attempts yet.</p> : <ol className="bug-timeline">{selected.verifications.map((attempt) => <li key={attempt.id}><strong>{attempt.status}</strong><time>{new Date(attempt.started_at).toLocaleString()}</time>{attempt.repro_path && <code>{attempt.repro_path}</code>}{attempt.output_tail && <pre>{attempt.output_tail}</pre>}</li>)}</ol>}
        </article>}
      </div>
    </section>
  );
}
