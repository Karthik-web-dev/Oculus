import type { ScheduleUpdateRequest } from "./generated/contracts";

export const oculusApiUrl = import.meta.env.VITE_OCULUS_API_URL || "/api";

/** Headers for same-origin API and SSE requests authenticated by the HttpOnly cookie. */
export function apiHeaders(): Headers {
  const headers = new Headers({ "X-Oculus-Session": "1" });
  return headers;
}

/** Fetch an API path with same-origin cookie credentials. */
export function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = apiHeaders();
  new Headers(init.headers).forEach((value, key) => headers.set(key, value));
  if (init.body) headers.set("Content-Type", "application/json");
  return fetch(`${oculusApiUrl}${path}`, { ...init, headers, credentials: "same-origin" });
}

export function updateSchedule(scheduleId: string, changes: ScheduleUpdateRequest): Promise<Response> {
  return apiFetch(`/schedules/${encodeURIComponent(scheduleId)}`, {
    method: "PATCH",
    body: JSON.stringify(changes),
  });
}

export function compareApplicationRuns(
  applicationId: string,
  fullRunId: string,
  incrementalRunId: string,
): Promise<Response> {
  const query = new URLSearchParams({ full_run_id: fullRunId, incremental_run_id: incrementalRunId });
  return apiFetch(`/applications/${encodeURIComponent(applicationId)}/run-comparisons?${query.toString()}`);
}

export interface RunComparisonSide {
  run_id: string;
  status: string;
  scan_mode: string;
  deployment_id?: string | null;
  run_complete: boolean | null;
  budget_limited: boolean;
  complete_for_comparison: boolean;
  count_data_valid: boolean;
  total_case_count: number | null;
  selected_case_count: number | null;
  skipped_case_count: number | null;
  executed_case_count: number | null;
  outcomes: { PASS: number; FAIL: number; INCONCLUSIVE: number } | null;
  raw_finding_count: number | null;
  detection_evidence_complete: boolean;
  detected_bug_ids: string[] | null;
  duration_seconds: number | null;
  llm_calls: number | null;
  tokens_used: number | null;
  estimated_cost_usd: number | null;
  cache: { plan_reused: boolean | null; candidate_source: string | null; source_run_id: string | null };
  selection: { execution_mode?: string; fallback_reasons: string[] | null; unknown_surfaces: string[] | null };
  unknown_metrics: string[];
}

export interface RunComparisonResponse {
  application_id: string;
  full: RunComparisonSide;
  incremental: RunComparisonSide;
  comparison: {
    same_deployment: boolean;
    detection_parity: boolean | null;
    detection_recall_vs_full: number | null;
    missed_bug_ids: string[] | null;
    observed_case_savings_fraction: number | null;
    validated_case_savings_fraction: number | null;
    savings_claim_eligible: boolean;
    deltas_incremental_minus_full: Record<string, number | null>;
    warnings: string[];
    metric_caveats: string[];
  };
}

export interface DeploymentSummary {
  id: string;
  application_id: string;
  deployment_key: string;
  target_url: string;
  environment: string;
  source_revision?: string | null;
  created_at: string;
}

export interface ScheduleSummary {
  id: string;
  application_id: string;
  interval_seconds: number;
  timezone: string;
  enabled: boolean;
  next_run_at: string;
  created_at: string;
}
