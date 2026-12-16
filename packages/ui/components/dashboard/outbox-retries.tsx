import { useState } from "react";
import { apiFetch } from "@/lib/api";

export interface OutboxItem { id: string; status: string; attempts: number; last_error?: string | null; created_at: string }

export function OutboxRetries({ provider, recent, onRetry }: { provider: "slack" | "jira" | "linear"; recent: OutboxItem[]; onRetry?: () => void }) {
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  async function retry(id: string) {
    setBusy(id); setMessage("");
    try {
      const response = await apiFetch(`/integrations/${provider}/outbox/${encodeURIComponent(id)}/retry`, { method: "POST" });
      const body = await response.json() as { detail?: string };
      if (!response.ok) throw new Error(body.detail || `Retry failed (${response.status})`);
      setMessage("Retry queued."); onRetry?.();
    } catch (reason) { setMessage(reason instanceof Error ? reason.message : "Retry could not be queued."); }
    finally { setBusy(""); }
  }
  const failed = recent.filter((item) => item.status === "failed");
  return <>
    {failed.length > 0 && <ul className="jira-mapping-list" aria-label={`${provider} failed deliveries`}>{failed.slice(0, 5).map((item) => <li key={item.id}>
      <span>{item.last_error || "Delivery failed"}</span><button className="btn btn-light btn-sm" type="button" disabled={Boolean(busy)} onClick={() => void retry(item.id)}>{busy === item.id ? "Queueing…" : "Retry"}</button>
    </li>)}</ul>}
    {message && <p role="status" aria-live="polite">{message}</p>}
  </>;
}
