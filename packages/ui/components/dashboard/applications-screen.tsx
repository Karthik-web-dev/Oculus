import { useCallback, useEffect, useState, type FormEvent } from "react";
import type { ApplicationSummary } from "@/lib/generated/contracts";
import { apiFetch, oculusApiUrl, type DeploymentSummary } from "@/lib/api";
import type { RunDraft } from "@/components/dashboard/new-run-screen";
import { ScheduleManager } from "@/components/dashboard/schedule-manager";
import { SlackIntegrationStatus } from "@/components/dashboard/slack-integration-status";
import { JiraIntegrationStatus } from "@/components/dashboard/jira-integration-status";
import { LinearIntegrationStatus } from "@/components/dashboard/linear-integration-status";
import { RunComparisonPanel } from "@/components/dashboard/run-comparison-panel";

interface ApplicationResponse { items: ApplicationSummary[]; total: number }

export function ApplicationsScreen({ onRun }: { onRun: (app: ApplicationSummary) => void }) {
  const [items, setItems] = useState<ApplicationSummary[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState({ name: "", url: "", environment: "", spec: "", criticalPaths: "" });
  const [deploymentApp, setDeploymentApp] = useState<string | null>(null);
  const [scheduleApp, setScheduleApp] = useState<string | null>(null);
  const [deployments, setDeployments] = useState<DeploymentSummary[]>([]);
  const [deploymentDraft, setDeploymentDraft] = useState({ deploymentKey: "", targetUrl: "", environment: "staging", sourceRevision: "" });
  const [draft, setDraft] = useState({ name: "", url: "", environment: "staging", spec: "", criticalPaths: "" });

  const refresh = useCallback(async () => {
    try {
      const response = await apiFetch("/applications");
      const body = await response.json() as ApplicationResponse | { detail?: string };
      if (!response.ok) throw new Error("detail" in body ? body.detail || `Request failed (${response.status})` : `Request failed (${response.status})`);
      setItems((body as ApplicationResponse).items);
      setError("");
    } catch (reason) {
      setError(reason instanceof TypeError ? `Can't reach the Oculus API at ${oculusApiUrl}.` : reason instanceof Error ? reason.message : "Applications could not be loaded.");
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError("");
    try {
      const response = await apiFetch("/applications", {
        method: "POST",
        body: JSON.stringify({
          name: draft.name,
          url: draft.url,
          environment: draft.environment,
          spec: draft.spec,
          critical_paths: draft.criticalPaths.split("\n").map((value) => value.trim()).filter(Boolean),
        }),
      });
      const body = await response.json() as ApplicationSummary | { detail?: string };
      if (!response.ok) throw new Error("detail" in body ? body.detail || `Registration failed (${response.status})` : `Registration failed (${response.status})`);
      setDraft({ name: "", url: "", environment: "staging", spec: "", criticalPaths: "" });
      await refresh();
    } catch (reason) {
      setError(reason instanceof TypeError ? `Can't reach the Oculus API at ${oculusApiUrl}.` : reason instanceof Error ? reason.message : "Application could not be registered.");
    } finally {
      setSaving(false);
    }
  }

  function beginEdit(app: ApplicationSummary) {
    setEditingId(app.id);
    setEditDraft({ name: app.name, url: app.url, environment: app.environment, spec: app.spec, criticalPaths: (app.critical_paths || []).join("\n") });
  }

  async function saveEdit(event: FormEvent) {
    event.preventDefault();
    if (!editingId) return;
    setSaving(true);
    setError("");
    try {
      const response = await apiFetch(`/applications/${encodeURIComponent(editingId)}`, { method: "PATCH", body: JSON.stringify({
        name: editDraft.name, url: editDraft.url, environment: editDraft.environment, spec: editDraft.spec,
        critical_paths: editDraft.criticalPaths.split("\n").map((value) => value.trim()).filter(Boolean),
      }) });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail || `Update failed (${response.status})`);
      setEditingId(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof TypeError ? `Can't reach the Oculus API at ${oculusApiUrl}.` : reason instanceof Error ? reason.message : "Application could not be updated.");
    } finally { setSaving(false); }
  }

  async function showDeployments(app: ApplicationSummary) {
    if (deploymentApp === app.id) { setDeploymentApp(null); return; }
    setDeploymentApp(app.id);
    setDeploymentDraft({ deploymentKey: "", targetUrl: app.url, environment: app.environment, sourceRevision: "" });
    await loadDeployments(app.id);
  }

  async function loadDeployments(applicationId: string) {
    try {
      const response = await apiFetch(`/applications/${encodeURIComponent(applicationId)}/deployments`);
      const body = await response.json() as { items?: DeploymentSummary[]; detail?: string };
      if (!response.ok) throw new Error(body.detail || `Could not load deployments (${response.status})`);
      setDeployments(body.items || []);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Deployments could not be loaded."); }
  }

  async function registerDeployment(event: FormEvent) {
    event.preventDefault();
    if (!deploymentApp) return;
    setSaving(true);
    setError("");
    try {
      const response = await apiFetch(`/applications/${encodeURIComponent(deploymentApp)}/deployments`, { method: "POST", body: JSON.stringify({
        deployment_key: deploymentDraft.deploymentKey, target_url: deploymentDraft.targetUrl,
        environment: deploymentDraft.environment, source_revision: deploymentDraft.sourceRevision || null,
      }) });
      const body = await response.json() as DeploymentSummary | { detail?: string };
      if (!response.ok) throw new Error("detail" in body ? body.detail || `Registration failed (${response.status})` : `Registration failed (${response.status})`);
      setDeploymentDraft({ ...deploymentDraft, deploymentKey: "", sourceRevision: "" });
      await loadDeployments(deploymentApp);
    } catch (reason) { setError(reason instanceof TypeError ? `Can't reach the Oculus API at ${oculusApiUrl}.` : reason instanceof Error ? reason.message : "Deployment could not be registered."); }
    finally { setSaving(false); }
  }

  return (
    <section className="product-screen">
      <header className="screen-head"><div><h1>Applications</h1><p>Registered targets, environments, and critical paths.</p></div></header>
      {error && <div className="notice error" role="alert"><p>{error}</p></div>}
      <SlackIntegrationStatus />
      <JiraIntegrationStatus />
      <LinearIntegrationStatus />
      <RunComparisonPanel applications={items.map(({ id, name }) => ({ id, name }))} />
      <div className="product-grid">
        <div className="panel product-panel">
          <h2>Register an application</h2>
          <form className="product-form" onSubmit={(event) => void submit(event)}>
            <label htmlFor="app-name">Name</label>
            <input id="app-name" required maxLength={120} value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
            <label htmlFor="app-url">Authorized app URL</label>
            <input id="app-url" type="url" required value={draft.url} onChange={(event) => setDraft({ ...draft, url: event.target.value })} placeholder="http://localhost:3100" />
            <label htmlFor="app-environment">Environment</label>
            <input id="app-environment" required maxLength={80} value={draft.environment} onChange={(event) => setDraft({ ...draft, environment: event.target.value })} />
            <label htmlFor="app-spec">Expected behavior</label>
            <textarea id="app-spec" required rows={5} value={draft.spec} onChange={(event) => setDraft({ ...draft, spec: event.target.value })} />
            <label htmlFor="app-critical">Critical paths, one per line</label>
            <textarea id="app-critical" rows={3} value={draft.criticalPaths} onChange={(event) => setDraft({ ...draft, criticalPaths: event.target.value })} placeholder="/login\n/checkout" />
            <button className="btn btn-primary" type="submit" disabled={saving}>{saving ? "Saving…" : "Register application"}</button>
          </form>
        </div>
        <div className="panel product-panel">
          <h2>Registered targets</h2>
          {!loaded ? <p className="panel-empty">Loading applications…</p> : items.length === 0 ? <p className="panel-empty">No applications registered yet.</p> : (
            <ul className="product-list">
              {items.map((app) => (
                <li key={app.id}>
                  <div><strong>{app.name}</strong><small>{app.environment} · {app.run_count ?? 0} runs · {app.open_bug_count ?? 0} open bugs</small><code>{app.url}</code></div>
                  <div className="product-actions"><button className="btn btn-light btn-sm" type="button" onClick={() => onRun(app)}>Run QA</button><button className="btn btn-light btn-sm" type="button" onClick={() => beginEdit(app)}>Edit</button><button className="btn btn-light btn-sm" type="button" onClick={() => void showDeployments(app)}>Deployments</button><button className="btn btn-light btn-sm" type="button" onClick={() => setScheduleApp(scheduleApp === app.id ? null : app.id)}>Schedule</button></div>
                  {app.critical_paths?.length ? <small className="product-paths">Critical paths · {app.critical_paths.join(", ")}</small> : null}
                  {editingId === app.id && <form className="product-form" onSubmit={(event) => void saveEdit(event)}>
                    <label htmlFor={`edit-name-${app.id}`}>Name</label><input id={`edit-name-${app.id}`} required maxLength={120} value={editDraft.name} onChange={(event) => setEditDraft({ ...editDraft, name: event.target.value })} />
                    <label htmlFor={`edit-url-${app.id}`}>Authorized app URL</label><input id={`edit-url-${app.id}`} type="url" required value={editDraft.url} onChange={(event) => setEditDraft({ ...editDraft, url: event.target.value })} />
                    <label htmlFor={`edit-environment-${app.id}`}>Environment</label><input id={`edit-environment-${app.id}`} required maxLength={80} value={editDraft.environment} onChange={(event) => setEditDraft({ ...editDraft, environment: event.target.value })} />
                    <label htmlFor={`edit-spec-${app.id}`}>Expected behavior</label><textarea id={`edit-spec-${app.id}`} required rows={4} value={editDraft.spec} onChange={(event) => setEditDraft({ ...editDraft, spec: event.target.value })} />
                    <label htmlFor={`edit-critical-${app.id}`}>Critical paths</label><textarea id={`edit-critical-${app.id}`} rows={3} value={editDraft.criticalPaths} onChange={(event) => setEditDraft({ ...editDraft, criticalPaths: event.target.value })} />
                    <button className="btn btn-primary" type="submit" disabled={saving}>{saving ? "Saving…" : "Save changes"}</button><button className="btn btn-light" type="button" onClick={() => setEditingId(null)}>Cancel</button>
                  </form>}
                  {deploymentApp === app.id && <div className="product-deployments"><h3>Deployment history</h3><ul>{deployments.map((deployment) => <li key={deployment.id}><strong>{deployment.deployment_key}</strong><small>{deployment.environment} · {deployment.source_revision || "revision unavailable"}</small><code>{deployment.target_url}</code></li>)}</ul>
                    <form className="product-form" onSubmit={(event) => void registerDeployment(event)}><label htmlFor={`deployment-key-${app.id}`}>Deployment key</label><input id={`deployment-key-${app.id}`} required value={deploymentDraft.deploymentKey} onChange={(event) => setDeploymentDraft({ ...deploymentDraft, deploymentKey: event.target.value })} placeholder="build-2026.12.16" />
                      <label htmlFor={`deployment-url-${app.id}`}>Deployment URL</label><input id={`deployment-url-${app.id}`} required type="url" value={deploymentDraft.targetUrl} onChange={(event) => setDeploymentDraft({ ...deploymentDraft, targetUrl: event.target.value })} />
                      <label htmlFor={`deployment-env-${app.id}`}>Environment</label><input id={`deployment-env-${app.id}`} required value={deploymentDraft.environment} onChange={(event) => setDeploymentDraft({ ...deploymentDraft, environment: event.target.value })} />
                      <label htmlFor={`deployment-revision-${app.id}`}>Source revision</label><input id={`deployment-revision-${app.id}`} value={deploymentDraft.sourceRevision} onChange={(event) => setDeploymentDraft({ ...deploymentDraft, sourceRevision: event.target.value })} />
                      <button className="btn btn-primary" type="submit" disabled={saving}>{saving ? "Saving…" : "Record deployment"}</button></form></div>}
                  {scheduleApp === app.id && <ScheduleManager applicationId={app.id} />}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}

export function applicationRunDraft(app: ApplicationSummary): RunDraft {
  return { url: app.url, spec: app.spec, mode: "real", application_id: app.id, scan_mode: "full" };
}
