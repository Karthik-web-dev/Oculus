# Oculus Next Seven Implementation Plan

This plan selects seven small vertical slices from the remaining P0 work in `D:/Downloads/OCULUS_CODEX_IMPLEMENTATION_HANDOFF.md`. The order addresses authorization first, then deployment triggers, reusable QA data and its cache, scheduling controls, one issue-tracker loop, and measurable run comparisons. PostgreSQL remains the authoritative store. Redis remains disposable derived state.

## Selected sequence

1. N1 — Production-safe API sessions and removal of build-time browser tokens (D10, D9)
2. N2 — Signed, replay-resistant deployment webhook (D5, D10)
3. N3 — Persist reusable test plans and dependency provenance (D1, D3)
4. N4 — Redis cache for validated reusable plans (D2, D3)
5. N5 — Schedule edit, pause, and resume lifecycle (D5, D9)
6. N6 — Jira Cloud issue create/update synchronization (D7)
7. N7 — Full-versus-incremental run comparison and dashboard metrics (D9, D12)

## N1 — Production-safe API sessions and browser credential handling

**Files and changes**

- `packages/agent/src/oculus/config.py`: add an explicit deployment mode and production validation. Production requires a nonempty `OCULUS_API_TOKEN`, PostgreSQL `OCULUS_DATABASE_URL`, and private-target access disabled.
- `packages/agent/src/oculus/api/__init__.py`: make startup validate production configuration; add session create/status/delete routes; extend `require_api_token` to accept a short-lived signed HttpOnly session cookie or existing bearer token. Cookie expiry, Secure, SameSite, and CSRF behavior must be explicit.
- `packages/ui/lib/api.ts`: remove `VITE_OCULUS_API_TOKEN` use and send same-origin requests with credentials.
- `packages/ui/components/dashboard/Workspace.tsx` and a focused auth component/test: provide token exchange and signed-in/out UI without persisting the raw API token.
- `packages/ui/nginx.conf`, `packages/ui/Dockerfile`, and `docker-compose.yml`: proxy `/api/` and WebSocket requests to the agent; stop baking tokens into static assets; keep local ports bound to loopback.
- `.env.example`, `docs/HOW_TO_RUN.md`, `packages/agent/tests/test_api.py`, and UI auth tests: document local and production modes and test missing-token startup, cookie expiry/logout, and endpoint protection.

**Edge cases**: missing production token, wrong token, cookie expiry/tampering, browser reload, logout, local HTTP development, SSE and WebSocket auth, and direct API access.

## N2 — Signed deployment webhook

**Files and changes**

- New `packages/agent/src/oculus/webhooks.py`: implement canonical request HMAC verification, constant-time comparison, timestamp tolerance, payload size limit, and event ID validation.
- `packages/agent/src/oculus/config.py` and `.env.example`: configure webhook secret and allowed clock skew.
- `packages/agent/src/oculus/api/__init__.py`: add `POST /webhooks/deployments`; validate signature before resolving application/deployment; enqueue through the existing deployment run path with a stable deployment idempotency key.
- `packages/agent/src/oculus/run_store.py`: expose the existing deployment-trigger enqueue as a reusable method without duplicating run/job creation.
- New webhook/API tests and `CONTRACTS.md`/`docs/HOW_TO_RUN.md`: cover valid, invalid, stale, malformed, unknown deployment, and replayed deliveries.

**Edge cases**: replay within and outside clock window, duplicate delivery, deployment from another app, malformed JSON, large body, secret rotation, and database retry after an accepted request.

## N3 — Persist reusable test plans and dependency provenance

**Files and changes**

- `packages/agent/src/oculus/persistence.py` and Alembic `0007_test_plan_snapshots.py`: add immutable per-run `test_plan_snapshots` keyed to run/application, with app revision, deployment, spec fingerprint, surface fingerprint, plan schema version, test cases, dependency completeness/provenance, and creation time.
- `packages/agent/src/oculus/run_store.py`: add `record_test_plan`, `get_test_plan`, and `latest_test_plan_candidate`, validating run ownership and bounding serialized input.
- `packages/agent/src/oculus/api/__init__.py`: persist valid live-run plans from the completed `state.json`; expose authenticated plan history/latest metadata.
- Add Postgres/SQLite migration checks and store/API tests for incomplete plans, wrong app/deployment, version mismatch, and restart persistence.

**Edge cases**: fixture runs, cancelled/incomplete runs, missing dependencies, stale app revision, mismatched deployment/spec/surface fingerprints, oversized plan JSON, and duplicate run writes.

## N4 — Redis cache for validated reusable plans

**Files and changes**

- `packages/agent/src/oculus/cache.py`: add plan-specific cache helpers using the existing namespace, TTL, JSON validation, counters, and fail-open behavior.
- `packages/agent/src/oculus/api/__init__.py`, `packages/agent/src/oculus/graph/build.py`, and `packages/agent/src/oculus/graph/state.py` (or actual state declaration): pass a candidate plan to the generate phase; reuse only after application revision, deployment, spec fingerprint, surface fingerprint, and schema version match; rebind cases against current elements.
- `packages/agent/src/oculus/run_store.py`: make PostgreSQL snapshots the cache-miss source and invalidate plan keys on app/spec/deployment changes.
- Add selector/cache/graph/API tests proving a hit never marks tests as executed and a miss, invalid value, stale candidate, or Redis outage regenerates the plan.

**Implementation note**: schema version 2 snapshots cache generated, pre-binding cases in `generated_test_cases.json` so reuse can bind against the current element catalog without duplicating reveal steps. Redis keys include the app revision, deployment, request-spec fingerprint, and plan schema. The graph confirms parsed-spec and freshly explored surface fingerprints before skipping generation.

**Edge cases**: stale or corrupt cache, deployment change, incomplete surface capture, changed prompt/schema version, Redis outage, and app isolation.

## N5 — Schedule lifecycle controls

**Files and changes**

- `packages/agent/src/oculus/run_store.py`: add `update_schedule` and `set_schedule_enabled`; preserve interval/timezone validation; pause prevents due ticks and resume computes a future next tick rather than enqueuing missed ticks in a burst.
- `packages/agent/src/oculus/api/__init__.py`: add authenticated PATCH schedule endpoint and return updated schedule summary.
- `packages/ui/lib/api.ts`, `packages/ui/components/dashboard/schedule-manager.tsx`, and UI tests: add pause/resume/edit controls and render enabled/paused state.
- Extend store/API tests for race with a due tick, invalid interval/timezone, missing schedule, and resume behavior.

**Implementation note**: pause/resume and schedule edits use a row lock shared with due-tick dispatch. Resume schedules the next run one full interval after now, and the scheduler includes the application revision in its durable job payload.

**Edge cases**: pause concurrent with scheduler claim, overdue schedule resume, no-op edits, invalid timezone, and delete while paused.

## N6 — Jira Cloud issue synchronization

### Execution plan and file-level changes

N6 follows N5. N7 remains blocked until Jira delivery and status reporting are complete because it uses separate run-reporting surfaces and should not share this migration/API/UI change set.

- `packages/agent/src/oculus/persistence.py`: add `jira_issue_mappings`, keyed by provider/application/bug, with an external issue ID/key, browse URL, project, create state, and timestamps. Unique constraints prevent two mappings for one bug and duplicate Jira issue identities.
- `packages/agent/migrations/versions/0008_jira_issue_mappings.py`: create the mapping table and application/bug index. Keep mappings across bug status changes and do not cascade-delete externally referenced issues.
- `packages/agent/src/oculus/config.py`, `.env.example`, `docker-compose.yml`: add Jira base URL, email, API token, project key, and issue type. Credentials remain process environment settings. The adapter accepts only an HTTPS `*.atlassian.net` site URL and disables redirects.
- `packages/agent/src/oculus/run_store.py`: generalize outbox enqueue, claim, count, and list methods with an optional provider argument while retaining Slack as the default. Add a Jira sync payload for every bug lifecycle event in the existing transaction, plus mapping lookup, reservation, successful mapping persistence, and status-list methods. Claims lock the affected bug row to serialize issue create/update for the same bug across workers.
- `packages/agent/src/oculus/integrations/outbox_worker.py`: accept a provider-scoped claim and safe provider label while preserving the Slack worker's default and retry semantics.
- New `packages/agent/src/oculus/integrations/jira.py`: implement bounded Jira REST v3 requests, Basic auth from environment-only email/token, ADF description generation, stable Oculus marker label, create reconciliation through enhanced JQL search, and summary/description/labels updates. Do not transition workflow status. Jira error messages never contain response bodies, request URLs, or credentials.
- `packages/agent/src/oculus/api/__init__.py`: run an independently configured Jira worker and expose authenticated `/integrations/jira` status with enabled state, outbox counts, and bounded mappings. The route never returns credentials.
- `packages/ui/lib/api.ts`, a focused Jira integration status component, `packages/ui/components/dashboard/Workspace.tsx`, UI CSS, and API tests: show Jira enabled state, delivery counts, and linked issue keys without any credential-entry UI.
- `packages/agent/tests/test_jira_adapter.py`, `packages/agent/tests/test_integration_outbox.py`, `packages/agent/tests/test_api.py`, migration tests, and `packages/ui/lib/api.test.ts`: cover URL/auth validation, create/update, marker reconciliation, ambiguous create, malformed responses, retry classifications, concurrency, same-transaction enqueue, mapping visibility, provider isolation, and credential redaction.
- `docs/HOW_TO_RUN.md`, `docs/architecture.md`, and this progress record: document environment setup, permissions/scopes, retry behavior, limitations, and acceptance results.

Important edge handling: an ambiguous Jira create is reconciled by a stable `oculus-bug-<bug id>` label before any second create. If the search cannot establish whether the first request created an issue, the worker retries reconciliation without issuing another create. A permanently unresolved create remains visible for operator action. Later lifecycle jobs reload the current bug snapshot before delivery, so old outbox events cannot overwrite newer title/status data. Evidence paths and report bodies are excluded from Jira payloads. Slack remains on its existing payload and default provider claim path.

**Files and changes**

- New `packages/agent/src/oculus/integrations/jira.py`: async Jira Cloud REST v3 adapter with fixed configured origin, bounded timeouts, no redirects, safe error classification, issue creation and field update. Use `POST /rest/api/3/issue` and `PUT /rest/api/3/issue/{issueIdOrKey}`.
- `packages/agent/src/oculus/persistence.py` and Alembic `0008_jira_issue_mappings.py`: add provider/application/bug mapping with Jira issue key/URL and unique constraints.
- `packages/agent/src/oculus/run_store.py` and `packages/agent/src/oculus/integrations/outbox_worker.py`: generalize provider claims and persist Jira issue mapping after successful create; enqueue issue updates on later lifecycle events.
- `packages/agent/src/oculus/config.py`, `.env.example`, Compose, API integration status, applications/bugs UI, docs, and mocked adapter/store/API tests: environment-only credentials, mapping status, retry behavior, duplicate events, permanent errors, and secret-safe output.

**Edge cases**: concurrent create attempts, duplicate webhook/event, revoked token, 429 and Retry-After, 4xx/5xx, malformed Jira response, issue transition not accepted as a field update, and sensitive evidence exclusion.

## N7 — Run comparison and benchmark reporting

### Execution plan and file-level changes

- `packages/agent/src/oculus/run_store.py`: add an application-scoped comparison-pair lookup that returns only the two requested run rows and a query for persisted bug IDs linked through `bug_occurrences`. Reject absent/cross-application rows at the API boundary.
- `packages/agent/src/oculus/api/__init__.py`: add authenticated `GET /applications/{application_id}/run-comparisons?full_run_id=...&incremental_run_id=...`. Read bounded `state.json` summaries safely. Require real, completed runs in full and incremental requested modes. Return each side's scan mode/status, total/selected/skipped/executed cases, verdict counts, persisted finding IDs, duration, LLM calls/tokens/estimated cost, plan-cache reuse/source, fallback reasons, unknown surfaces, and explicit missing-metric fields. Include deltas, detection parity/recall, comparability warnings, and expose a validated savings claim only when parity and deployment identity are established.
- `packages/agent/src/oculus/incremental.py`: revise offline `score_incremental` so observed case savings remain visible while a savings claim is null/ineligible unless every full-run finding is present in the incremental results. Preserve missed finding IDs and zero-denominator behavior.
- `packages/agent/tests/test_incremental_benchmark.py`, new API comparison tests, and application/run-store tests: verify valid same-app pairs, mode checks, cross-app rejection, missing or malformed state, missing metrics, all verdict counts, no findings, missed findings, zero cases, deployment mismatch, unknown fallback surfaces, and claim gating.
- `packages/ui/lib/api.ts`: add types and a typed comparison request helper. New `packages/ui/components/dashboard/run-comparison-panel.tsx` and `packages/ui/components/dashboard/applications-screen.tsx` changes show selectable full/incremental runs and side-by-side observed results, metric deltas, fallback/unknown notes, cache provenance, and whether a savings claim is supported.
- `packages/ui/lib/api.test.ts`, dashboard CSS, and focused UI tests: cover encoded application/run IDs, paired run selection, unknown metric display, parity warning, and no unsupported savings claim.
- `benchmarks/scripts/incremental_benchmark.py` and `docs/benchmark.md`: document fixture-based score output with observed savings separate from parity-gated savings claims. Keep performance claims tied to a full-run reference and comparable deployment.
- `docs/architecture.md` and this progress record: record the endpoint/data contract and verification.

Edge handling decisions: comparisons require two completed real runs with requested modes matching the named full and incremental sides. Both must belong to the same application. Budget-limited or incomplete state may still be shown for observation but is ineligible for savings claims. Detection parity is unknown unless state bug reports match persisted occurrence evidence on both runs. If deployment IDs differ or either is unknown, metrics remain reportable but the comparison is marked not comparable for savings claims. Missing, corrupt, or oversized state and malformed counts yield explicit unknown fields rather than invented zeros. Recorded and fixture runs are rejected. A zero full-case denominator yields an unknown savings fraction.

**Files and changes**

- `packages/agent/src/oculus/run_store.py`: add application-scoped run comparison query with explicit baseline/current run IDs and persisted summary metrics.
- `packages/agent/src/oculus/api/__init__.py`: add authenticated `GET /applications/{id}/run-comparisons` endpoint that compares actual execution counts, findings, duration, model calls/tokens/cost where available, cache counts, and selection fallback.
- `packages/ui/components/dashboard/applications-screen.tsx` or a dedicated run-comparison component, `packages/ui/lib/api.ts`, and styles/tests: show full and incremental runs side by side, clearly marking missing metrics and skipped tests.
- `benchmarks/scripts/` and `docs/benchmark.md`: add reproducible comparison output and avoid claiming savings without detection parity against a full-run reference.

**Edge cases**: cross-application run IDs, missing/incomplete metrics, recorded/fixture runs, no full baseline, denominator zero, and changed model/budget/environment.

## Shared files and conflict controls

- `api/__init__.py` is shared by N1, N2, N3, N4, N5, N6, and N7. Apply one feature at a time and run focused API tests before continuing.
- `persistence.py`, migrations, and `run_store.py` are shared by N2 through N7. Keep one migration per schema phase, preserve migration order, and exercise PostgreSQL `RETURNING`/locking behavior.
- `cache.py`, graph generation/state, and application revision/deployment keys are shared by N3 and N4. Finish durable plan semantics before adding cache reuse.
- Integration outbox and configuration are shared by N1 and N6. Keep credentials out of the UI bundle, API responses, outbox payloads, and logs.
- Dashboard application/workspace components are shared by N1, N5, N6, and N7. Use feature-scoped components and avoid unrelated redesign.

## Acceptance and verification

- Every feature is implemented before the next begins, with tests, docs, progress updates, and a feature-by-feature audit.
- PostgreSQL is used for product persistence and integration verification. SQLite is acceptable only for isolated unit/migration tests.
- Production configuration fails closed; raw API credentials never appear in generated assets; signed webhooks reject stale/replayed/invalid requests.
- Reusable plans persist across process restart and are reused only when all compatibility fingerprints match; cache loss always regenerates from PostgreSQL/graph.
- Schedule pause/resume does not create catch-up bursts or duplicate jobs.
- Jira retries are idempotent, use configured Jira REST v3 endpoints, never include secrets in errors, and keep external mappings in PostgreSQL.
- Comparison metrics use observed run data and show unknown values honestly. Full-run comparison remains the reference for any savings claim.
- Final response records exact commands, outcomes, environment limits, and any partial features.
