import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { OutboxRetries, type OutboxItem } from "./outbox-retries";

interface JiraStatus {
  enabled: boolean;
  counts: Record<string, number>;
  mappings: { bug_id: string; issue_key?: string | null; browse_url?: string | null; state: string }[];
  recent: OutboxItem[];
}

export function JiraIntegrationStatus() {
  const [status, setStatus] = useState<JiraStatus | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    void apiFetch("/integrations/jira").then(async (response) => {
      const body = await response.json() as JiraStatus | { detail?: string };
      if (!response.ok) throw new Error("detail" in body ? body.detail || `Request failed (${response.status})` : `Request failed (${response.status})`);
      if (active) setStatus(body as JiraStatus);
    }).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : "Jira integration status is unavailable.");
    });
    return () => { active = false; };
  }, []);

  if (error) return <section className="panel product-panel" aria-label="Jira integration"><h2>Jira issue sync</h2><p className="notice error" role="alert">{error}</p></section>;
  if (!status) return <section className="panel product-panel" aria-label="Jira integration"><h2>Jira issue sync</h2><p className="panel-empty">Checking delivery status…</p></section>;
  return <section className="panel product-panel" aria-label="Jira integration">
    <h2>Jira issue sync</h2>
    <p>{status.enabled ? "Jira Cloud configured" : "Not configured · set Jira environment variables"}</p>
    <div className="product-actions"><span>{status.counts.queued ?? 0} queued</span><span>{status.counts.delivered ?? 0} synced</span><span>{status.counts.failed ?? 0} failed</span></div>
    {status.mappings.length > 0 && <ul className="jira-mapping-list">{status.mappings.slice(0, 5).map((mapping) => <li key={`${mapping.bug_id}:${mapping.issue_key ?? mapping.state}`}>
      <span>{mapping.bug_id.slice(0, 8)}</span>
      {mapping.browse_url && mapping.issue_key ? <a href={mapping.browse_url} target="_blank" rel="noreferrer">{mapping.issue_key}</a> : <span>{mapping.state}</span>}
    </li>)}</ul>}
    <OutboxRetries provider="jira" recent={status.recent || []} />
  </section>;
}
