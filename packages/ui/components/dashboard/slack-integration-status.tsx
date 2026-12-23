import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { OutboxRetries, type OutboxItem } from "./outbox-retries";

interface IntegrationStatus {
  enabled: boolean;
  counts: Record<string, number>;
  recent: OutboxItem[];
}

export function SlackIntegrationStatus() {
  const [status, setStatus] = useState<IntegrationStatus | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    void apiFetch("/integrations/slack").then(async (response) => {
      const body = await response.json() as IntegrationStatus | { detail?: string };
      if (!response.ok) throw new Error("detail" in body ? body.detail || `Request failed (${response.status})` : `Request failed (${response.status})`);
      if (active) setStatus(body as IntegrationStatus);
    }).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : "Slack integration status is unavailable.");
    });
    return () => { active = false; };
  }, []);

  if (error) return <section className="panel product-panel" aria-label="Slack integration"><h2>Slack notifications</h2><p className="notice error" role="alert">{error}</p></section>;
  if (!status) return <section className="panel product-panel" aria-label="Slack integration"><h2>Slack notifications</h2><p className="panel-empty">Checking delivery status…</p></section>;
  return <section className="panel product-panel" aria-label="Slack integration">
    <h2>Slack notifications</h2>
    <p>{status.enabled ? "Webhook configured" : "Not configured · set OCULUS_SLACK_WEBHOOK_URL"}</p>
    <div className="product-actions"><span>{status.counts.queued ?? 0} queued</span><span>{status.counts.delivered ?? 0} delivered</span><span>{status.counts.failed ?? 0} failed</span></div>
    {status.recent.some((item) => item.status === "failed") && <p className="notice error">A notification delivery failed. Review the outbox status for retry details.</p>}
    <OutboxRetries provider="slack" recent={status.recent} />
  </section>;
}
