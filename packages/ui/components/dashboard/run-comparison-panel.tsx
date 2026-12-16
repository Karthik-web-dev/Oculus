import { useEffect, useMemo, useState, type FormEvent } from "react";
import { apiFetch, compareApplicationRuns, type RunComparisonResponse } from "@/lib/api";

interface ApplicationOption { id: string; name: string }
interface RunOption {
  run_id: string;
  application_id?: string | null;
  mode: string;
  scan_mode: string;
  status: string;
  created_at: string;
}
interface RunList { items: RunOption[] }
interface PaginatedRunList extends RunList { total: number }

function display(value: number | string | null | undefined, unit = ""): string {
  if (value === null || value === undefined || value === "") return "Unknown";
  return `${value}${unit}`;
}

function percentage(value: number | null): string {
  return value === null ? "Unknown" : `${(value * 100).toFixed(1)}%`;
}

export function RunComparisonPanel({ applications }: { applications: ApplicationOption[] }) {
  const [runs, setRuns] = useState<RunOption[]>([]);
  const [runTotal, setRunTotal] = useState(0);
  const [applicationId, setApplicationId] = useState("");
  const [fullRunId, setFullRunId] = useState("");
  const [incrementalRunId, setIncrementalRunId] = useState("");
  const [comparison, setComparison] = useState<RunComparisonResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [runHistoryError, setRunHistoryError] = useState("");

  useEffect(() => {
    if (!applicationId && applications.length) setApplicationId(applications[0].id);
  }, [applicationId, applications]);

  useEffect(() => {
    if (!applicationId) return;
    let active = true;
    setRuns([]);
    setRunTotal(0);
    setRunHistoryError("");
    const query = new URLSearchParams({ limit: "100", offset: "0", application_id: applicationId });
    void apiFetch(`/runs?${query.toString()}`).then(async (response) => {
      const body = await response.json() as PaginatedRunList | { detail?: string };
      if (!response.ok || !("items" in body)) throw new Error("detail" in body ? body.detail || "Run history is unavailable." : "Run history is unavailable.");
      if (active) { setRuns(body.items); setRunTotal(body.total); }
    }).catch((reason: unknown) => {
      if (active) setRunHistoryError(reason instanceof Error ? reason.message : "Run history is unavailable.");
    });
    return () => { active = false; };
  }, [applicationId]);

  async function loadOlderRuns() {
    if (loadingOlder || !applicationId || runs.length >= runTotal) return;
    setLoadingOlder(true);
    setRunHistoryError("");
    const query = new URLSearchParams({ limit: "100", offset: String(runs.length), application_id: applicationId });
    try {
      const response = await apiFetch(`/runs?${query.toString()}`);
      const body = await response.json() as PaginatedRunList | { detail?: string };
      if (!response.ok || !("items" in body)) throw new Error("detail" in body ? body.detail || "Older runs are unavailable." : "Older runs are unavailable.");
      setRuns((previous) => [...previous, ...body.items]);
      setRunTotal(body.total);
    } catch (reason) {
      setRunHistoryError(reason instanceof Error ? reason.message : "Older runs are unavailable.");
    } finally {
      setLoadingOlder(false);
    }
  }

  const applicationRuns = useMemo(() => runs.filter((run) => (
    run.application_id === applicationId && run.mode === "real" && run.status === "completed"
  )), [runs, applicationId]);
  const fullRuns = useMemo(() => applicationRuns.filter((run) => run.scan_mode === "full"), [applicationRuns]);
  const incrementalRuns = useMemo(() => applicationRuns.filter((run) => run.scan_mode === "incremental"), [applicationRuns]);

  useEffect(() => {
    if (!fullRuns.some((run) => run.run_id === fullRunId)) setFullRunId(fullRuns[0]?.run_id ?? "");
    if (!incrementalRuns.some((run) => run.run_id === incrementalRunId)) setIncrementalRunId(incrementalRuns[0]?.run_id ?? "");
    setComparison(null);
  }, [applicationId, fullRuns, incrementalRuns, fullRunId, incrementalRunId]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!applicationId || !fullRunId || !incrementalRunId) return;
    setLoading(true);
    setError("");
    try {
      const response = await compareApplicationRuns(applicationId, fullRunId, incrementalRunId);
      const body = await response.json() as RunComparisonResponse | { detail?: string };
      if (!response.ok || !("comparison" in body)) throw new Error("detail" in body ? body.detail || `Comparison failed (${response.status})` : `Comparison failed (${response.status})`);
      setComparison(body);
    } catch (reason) {
      setComparison(null);
      setError(reason instanceof Error ? reason.message : "Run comparison is unavailable.");
    } finally {
      setLoading(false);
    }
  }

  return <section className="panel product-panel run-comparison-panel" aria-label="Full and incremental run comparison">
    <h2>Run comparison</h2>
    <p>Compare observed results from a completed full run and incremental run.</p>
    <form className="comparison-form" onSubmit={(event) => void submit(event)}>
      <label htmlFor="comparison-application">Application</label>
      <select id="comparison-application" value={applicationId} onChange={(event) => setApplicationId(event.target.value)}>
        {applications.map((application) => <option key={application.id} value={application.id}>{application.name}</option>)}
      </select>
      <label htmlFor="comparison-full-run">Full run</label>
      <select id="comparison-full-run" value={fullRunId} onChange={(event) => setFullRunId(event.target.value)} disabled={!fullRuns.length}>
        {fullRuns.map((run) => <option key={run.run_id} value={run.run_id}>{run.run_id.slice(0, 8)} · {new Date(run.created_at).toLocaleString()}</option>)}
      </select>
      <label htmlFor="comparison-incremental-run">Incremental run</label>
      <select id="comparison-incremental-run" value={incrementalRunId} onChange={(event) => setIncrementalRunId(event.target.value)} disabled={!incrementalRuns.length}>
        {incrementalRuns.map((run) => <option key={run.run_id} value={run.run_id}>{run.run_id.slice(0, 8)} · {new Date(run.created_at).toLocaleString()}</option>)}
      </select>
      <button className="btn btn-primary" disabled={loading || !fullRunId || !incrementalRunId} type="submit">{loading ? "Comparing…" : "Compare runs"}</button>
    </form>
    {!error && (!fullRuns.length || !incrementalRuns.length) && <p className="panel-empty">A completed real full run and incremental run are both needed.</p>}
    {runHistoryError && <p className="notice error" role="alert">{runHistoryError}</p>}
    {runs.length < runTotal && <button className="btn btn-secondary" type="button" onClick={() => void loadOlderRuns()} disabled={loadingOlder}>{loadingOlder ? "Loading…" : "Load older runs"}</button>}
    {error && <p className="notice error" role="alert">{error}</p>}
    {comparison && <>
      <div className={`comparison-claim ${comparison.comparison.savings_claim_eligible ? "supported" : "unsupported"}`}>
        {comparison.comparison.savings_claim_eligible
          ? `Validated case savings ${percentage(comparison.comparison.validated_case_savings_fraction)}`
          : `Observed case reduction ${percentage(comparison.comparison.observed_case_savings_fraction)} · savings claim not supported`}
      </div>
      <div className="comparison-columns">
        {([ ["Full run", comparison.full], ["Incremental run", comparison.incremental] ] as const).map(([title, side]) => <section key={title} aria-label={title}>
          <h3>{title}</h3>
          {(side.run_complete === false || side.budget_limited) && <p className="comparison-note">Partial or budget-limited run. Savings claims are unavailable.</p>}
          {side.run_complete === null && <p className="comparison-note">Run completeness is unknown. Savings claims are unavailable.</p>}
          <dl>
            <div><dt>Total / executed cases</dt><dd>{display(side.total_case_count)} / {display(side.executed_case_count)}</dd></div>
            <div><dt>Selected / skipped</dt><dd>{display(side.selected_case_count)} / {display(side.skipped_case_count)}</dd></div>
            <div><dt>PASS / FAIL / inconclusive</dt><dd>{side.outcomes ? `${side.outcomes.PASS} / ${side.outcomes.FAIL} / ${side.outcomes.INCONCLUSIVE}` : "Unknown"}</dd></div>
            <div><dt>Duration</dt><dd>{display(side.duration_seconds, " s")}</dd></div>
            <div><dt>LLM calls / tokens</dt><dd>{display(side.llm_calls)} / {display(side.tokens_used)}</dd></div>
            <div><dt>Estimated cost</dt><dd>{side.estimated_cost_usd === null ? "Unknown" : `$${side.estimated_cost_usd.toFixed(4)}`}</dd></div>
            <div><dt>Plan cache</dt><dd>{side.cache.plan_reused === null ? "Unknown" : side.cache.plan_reused ? `Reused · ${side.cache.candidate_source ?? "source unknown"}` : "Not reused"}</dd></div>
            <div><dt>Raw findings / linked bugs</dt><dd>{display(side.raw_finding_count)} / {side.detected_bug_ids?.length ?? "Unknown"}</dd></div>
          </dl>
          {side.selection.fallback_reasons?.length ? <p className="comparison-note">Fallback: {side.selection.fallback_reasons.join(", ")}</p> : null}
          {side.selection.unknown_surfaces?.length ? <p className="comparison-note">Unknown surfaces: {side.selection.unknown_surfaces.join(", ")}</p> : null}
          {side.unknown_metrics.length > 0 && <p className="comparison-note">Unavailable: {side.unknown_metrics.join(", ")}</p>}
        </section>)}
      </div>
      <section className="comparison-deltas" aria-label="Incremental minus full run metrics">
        <h3>Incremental minus full</h3>
        <p>Executed cases {display(comparison.comparison.deltas_incremental_minus_full.executed_case_count)}</p>
        <p>Duration {display(comparison.comparison.deltas_incremental_minus_full.duration_seconds, " s")}</p>
        <p>LLM calls {display(comparison.comparison.deltas_incremental_minus_full.llm_calls)}</p>
        <p>Tokens {display(comparison.comparison.deltas_incremental_minus_full.tokens_used)}</p>
        <p>Estimated cost {comparison.comparison.deltas_incremental_minus_full.estimated_cost_usd === null
          ? "Unknown" : `$${comparison.comparison.deltas_incremental_minus_full.estimated_cost_usd.toFixed(4)}`}</p>
      </section>
      <p className="comparison-parity">Detection parity {comparison.comparison.detection_parity === null
        ? "unknown because complete finding evidence is unavailable"
        : comparison.comparison.detection_parity
          ? "confirmed"
          : `not confirmed · ${comparison.comparison.missed_bug_ids?.length ?? 0} full-run finding(s) missed`}</p>
      {comparison.comparison.warnings.map((warning) => <p className="comparison-note" key={warning}>{warning.replaceAll("_", " ")}</p>)}
      <p className="comparison-note">Cost estimates can vary with model pricing or configuration.</p>
    </>}
  </section>;
}
