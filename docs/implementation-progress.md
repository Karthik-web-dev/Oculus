# Argus F1–F7 implementation progress

Last updated: 2026-12-16

## Specification and architecture

The repository-backed, dependency-ordered plan is [implementation-plan-f1-f7.md](implementation-plan-f1-f7.md). Work completed in order F2 → F1 → F3 → F4 → F5 → F6 → F7. PostgreSQL is the product source of truth; SQLite remains a local unit-test fallback. Redis stores only derived, invalidatable fingerprints. Evidence files and per-run LangGraph checkpoints remain in the artifact directory.

## Feature status and acceptance evidence

| Feature | Status | Acceptance criteria and current evidence |
| --- | --- | --- |
| F1 Application editing and deployment records | Implemented | Effective edits increment revision; deployment records are immutable and idempotent; runs link to matching deployment. Focused backend/API/migration tests: 15 passed; UI typecheck/build passed. |
| F2 Target security | Implemented | HTTP(S) canonicalization, host boundaries, DNS answer checks, private/metadata address restrictions, and per-request browser policy. Target policy: 14 passed; API subset: 10 passed. Browser binaries unavailable for browser-backed checks; DNS rebinding IP pinning is not guaranteed. |
| F3 Redis cache | Implemented | Versioned app-scoped surface fingerprint cache with TTL, validation, fail-open behavior, and invalidation on app/deployment/snapshot changes. Cache tests: 4 passed. PostgreSQL remains authoritative. Compose runtime was not verified because Docker Desktop is unavailable. |
| F4 Dependency-aware selection and benchmark | Implemented | Cases skip only with complete dependency maps and a trusted same-deployment baseline; critical/security cases run; unknown data forces a full run. Selector/benchmark/deployment tests: 11 passed. |
| F5 Durable runs, schedules, deployment triggers, recovery | Implemented | Atomic PostgreSQL run/job enqueue, idempotency keys, leases/retries/recovery, schedule tick persistence, and deployment triggers. Queue/worker/migration/API suite: 22 passed. Independent worker deployment remains limited by the process-local live screencast hub. |
| F6 Evidence-based fix verification | Implemented | Verification history is persisted against same-app deployments; PASS resolves only without a concurrent recurrence, FAIL reopens, ERROR preserves state. Verification/API/migration suite: 18 passed. |
| F7 Slack notifications | Implemented | Bug timeline/outbox enqueue is transactional and deduplicated; HTTPS Slack adapter bounds plain-text content, disallows redirects, classifies retryable/permanent failures, honors 429 Retry-After, and never returns the webhook secret; leased worker retries and status API/UI are present. Focused feature suite: 111 passed, 1 PostgreSQL integration skipped on the non-Postgres run, 1 browser-dependent API case deselected. PostgreSQL migration/concurrency/outbox subset: 7 passed. |

## F7 implementation details

- `ARGUS_SLACK_WEBHOOK_URL` configures the incoming webhook. It is not stored in PostgreSQL or returned by the status endpoint. Changing it requires restarting the service.
- `integration_outbox` is created by Alembic migration `0006_slack_outbox`. The outbox payload contains bounded bug metadata, not evidence blobs or the webhook URL.
- Outbox delivery is at least once: if Slack accepts a post and the process exits before acknowledgement, lease recovery can send it again. Slack incoming webhooks do not provide an idempotency key.
- Retryable failures use exponential backoff capped at one hour, with a longer Slack `Retry-After` honored. Permanent failures and exhausted attempts are visible as failed in `/integrations/slack` and the applications dashboard.
- Outbox delivery currently runs as a background task inside the API service, consistent with the existing API-hosted queue worker.

## Verification record

- Focused verification across shared contracts and all seven feature modules, API, persistence, worker, migration, and store tests — 111 passed, 1 skipped, 1 deselected. Skip is the PostgreSQL integration case when no DB URL is set; deselection requires Playwright browser binaries.
- PostgreSQL 18.4 disposable local integration: initialized a workspace-local cluster, applied Alembic migrations `0001` through `0006` with transactional PostgreSQL DDL, then ran migration/concurrent persistence plus all outbox tests — 7 passed. This uncovered and fixed psycopg `INSERT ... ON CONFLICT` rowcount ambiguity by using `RETURNING` to determine whether bug occurrences and trigger jobs were inserted. PostgreSQL integration coverage now asserts duplicate reports create no extra occurrence and duplicate trigger keys return the existing run.
- The available full suite was attempted with known browser launch tests deselected: 727 passed, 243 failed, 3 skipped, 4 deselected, 18 errors. The 18 setup errors explicitly report a missing Playwright Chromium executable; browser-driven failures therefore remain unverified in this environment. Use Playwright's browser install before interpreting those checks as product regressions.
- F7 targeted Ruff checks passed after fixing import order and adapter test compatibility.
- Earlier focused feature suites and UI checks are recorded above. A final full post-change test-suite run is pending; do not treat the baseline/full-run counts from earlier development as final validation.
- Known environment notes: Docker Desktop is not running; browser binaries are not installed; PostgreSQL-specific integration coverage needs `ARGUS_TEST_POSTGRES_URL`. UI Vite build may report the existing large-bundle advisory.

## Remaining verification and limitations

- UI typecheck, lint, all 13 UI tests, and production build pass. The Vite build reports a large bundle advisory (551 kB minified).
- Run PostgreSQL migration, concurrency, claim-locking, and outbox integration tests in an environment with `ARGUS_TEST_POSTGRES_URL` before production deployment.
- Run browser-backed end-to-end checks after installing Playwright browser binaries.
- Keep DNS rebinding, at-least-once Slack delivery, process-local live-view transport, and unavailable Compose runtime explicit as operational limitations.

## Next seven selected from the handoff

The repository-backed plan is in [implementation-plan-next7.md](implementation-plan-next7.md). The selected sequence is N1 production-safe sessions, N2 signed deployment webhook, N3 PostgreSQL test-plan snapshots, N4 Redis plan cache, N5 schedule lifecycle controls, N6 Jira issue synchronization, and N7 full/incremental comparison reporting. This order establishes access control before new webhooks, durable test-plan identity before caching, and provider-safe outbox behavior before Jira.

| Feature | Status | Acceptance evidence |
| --- | --- | --- |
| N1 Production-safe sessions and browser credential handling | Implemented | Production requires API token + PostgreSQL + public-target policy; browser exchanges the token for a signed 15-minute HttpOnly/SameSite cookie; Docker/Vite use same-origin proxy and no build-time token; cookie-authenticated APIs use a CSRF marker and WebSocket checks same origin. Backend auth/API: 21 passed, 1 browser-dependent test deselected; UI typecheck/lint/build and 14 tests pass. Docker/Nginx runtime remains unverified because Docker Desktop is unavailable. |
| N2 Signed deployment webhook | Implemented | `POST /webhooks/deployments` verifies bounded raw-body HMAC-SHA256 signatures in constant time, rejects stale/malformed/oversized requests, validates application target scope, and reuses the idempotent deployment trigger. Webhook/API/schema tests: 54 passed, 1 browser-dependent API case deselected; Ruff, schema consistency, and `git diff --check` passed. |
| N3 Persist test plans and dependency provenance | Implemented | Migration `0007_test_plan_snapshots` stores immutable, bounded snapshots with enqueue-time app revision, deployment, spec/surface fingerprints, surface completeness, cases, and per-case dependency provenance. Only completed live runs are snapshotted. Authenticated history/latest endpoints return metadata only. Store/restart, stale and incomplete compatibility, API scope/auth, and live completion-path tests pass; SQLite migration and PostgreSQL 0001–0007 migration/persistence test pass. |
| N4 Redis plan cache | Implemented | Redis stores app-scoped, TTL-bounded schema-v2 candidate snapshots. App revision, deployment, request-spec identity, parsed-spec hash, fresh surface hash, dependency completeness, and schema version are checked before reuse. Hits bypass generation only, then rebind against current elements and execute tests. Corrupt/stale entries are discarded; Redis failure falls through to PostgreSQL and safe graph generation. Focused suite: 34 passed, 1 skipped, 1 browser-dependent API case deselected; Ruff and `git diff --check` passed. PostgreSQL candidate query integration passed. Live Redis service verification remains unavailable because Docker Desktop is not running; adapter behavior is covered with an in-memory Redis client. |
| N5 Schedule lifecycle controls | Implemented | Typed authenticated `PATCH /schedules/{id}` edits interval/time zone and pauses/resumes under a schedule row lock. Resume sets the next tick to `now + interval`, and schedule jobs capture the app revision for plan compatibility. Unit/API/contracts and schedule/plan regression suite: 71 passed, 2 PostgreSQL cases skipped without the test URL, 1 browser-dependent case deselected; both PostgreSQL integration cases passed on temporary local clusters. UI: 6 tests, TypeScript, ESLint, and production build passed. |
| N6 Jira issue synchronization | Implemented | Migration `0008_jira_issue_mappings` persists one issue mapping per application bug. Transactional secret-free outbox events are serialized per bug; workers reload current bug state, create with a stable marker, reconcile uncertain create outcomes before another create, and update issue fields without workflow transitions. Combined N3–N7 regression: 108 passed, 3 skipped, 2 browser-dependent cases deselected. PostgreSQL migrations `0001–0008` and Jira claim serialization/mapping checks: 3 passed. UI 8 tests, typecheck, lint, and build passed. Live Jira was not called because no Jira account credentials were configured. |
| N7 Run comparison and benchmark reporting | Implemented | Authenticated application-scoped comparison reports counts, outcomes, duration, model/cache metrics, fallbacks, unknowns, parity, and deltas. Partial runs and missing occurrence evidence cannot validate savings. The UI supports paginated run selection. Combined N3–N7 regression: 108 passed, 3 skipped, 2 browser-dependent cases deselected. PostgreSQL filtered run-history query passed within the three-test migration/Jira integration check. UI 8 tests, typecheck, lint, and build passed. |

## N6 implementation audit

- [x] Configuration is environment-only, with a fixed HTTPS Atlassian Cloud origin, bounded HTTP requests, redirects disabled, and no credential values in status responses or errors. Configuration changes require a service restart, and only new bug lifecycle events are queued for Jira.
- [x] Every bug event enqueues a minimal Jira reference in the source transaction. Provider-scoped claims retain Slack defaults and serialize Jira deliveries per bug.
- [x] PostgreSQL migration stores unique application/bug mappings and issue identity. An uncertain create is searched by a stable label and will never issue a blind second create.
- [x] Create uses ADF and bounded metadata. Later lifecycle sync updates summary, description, and status labels without workflow transitions. Evidence paths and raw output are excluded.
- [x] Authenticated status endpoint and Applications UI show delivery counts and linked keys. Tests cover secret redaction, API auth, retries, permanent errors, malformed results, mapping, provider isolation, and serialization.
- [x] Verification passed for Python regression, PostgreSQL migrations/claiming, UI tests/typecheck/lint/build, Ruff, and whitespace checks. Browser-dependent live API test was excluded because Playwright Chromium is not installed. Jira Cloud end-to-end delivery remains unverified without configured account credentials. Create-time HTTP 429 preserves `Retry-After`, and mapped issue IDs, keys, and browse URLs are validated before persistence/use.

## N7 implementation audit

- [x] Authenticated comparison endpoint scopes both run IDs to the requested application and requires completed real full/incremental scan modes.
- [x] Bounded state summaries report executed/selected/skipped cases, PASS/FAIL/INCONCLUSIVE outcomes, raw findings, persisted bug IDs, duration, LLM calls/tokens/estimated cost, plan-cache reuse/source, selector fallbacks, and unknown surfaces.
- [x] Missing/corrupt/oversized artifacts, incomplete bug-occurrence history, budget-limited/partial runs, invalid verdicts, and inconsistent/non-integer counts remain unknown or ineligible for savings claims.
- [x] Observed case reduction is shown separately. A validated claim requires complete runs, internally consistent case data, detection evidence/parity, and the same known deployment. The offline benchmark scorer follows the same parity and deployment rule.
- [x] The dashboard selects application-scoped paginated runs and presents unknown metrics, partial runs, detection parity, deltas, and plan-cache provenance. Combined Python regression passed 108 cases with 3 environment skips and 2 browser-dependent deselections. UI 8 tests, typecheck, lint, and production build passed.

## Focused security follow-up

- Blocked browser service workers because Playwright request routing does not cover service-worker-handled requests. Added a browser regression test. The regression test passed after installing Chromium into the ignored `.tmp/playwright-browsers` cache.
- Target policy now rejects cloud metadata and all link-local addresses even when private-target testing is explicitly enabled. Added coverage for IPv4 metadata, ECS task credentials, AWS IPv6 metadata, and IPv6 link-local targets.
- Focused auth, target-policy, webhook, Slack, Jira, and API checks: 82 passed, 2 browser-related cases deselected. After installing Chromium into the ignored `.tmp/playwright-browsers` cache, the service-worker regression and previously excluded API security test passed. Chromium browser-session checks: 5 passed, 3 other-engine cases deselected. Ruff and `git diff --check` passed.
- DNS rebinding remains possible between target resolution and the browser's own connection. Preventing that race requires transport-level network enforcement and remains a deployment security requirement.

## Remaining P0 handoff implementation

The dependency-ordered plan is [implementation-plan-remaining.md](implementation-plan-remaining.md). Phases A–D are implemented. D8 P1/P2 extensions remain deferred. Phase E has working harnesses and regression coverage, but its real controlled benchmark matrix is not complete, so no new cost or detection-savings claim is made.

| Handoff area | Status | Implementation and acceptance evidence |
| --- | --- | --- |
| D6 inbound issue-resolution verification | Implemented and locally verified | Jira and Linear raw-body HMAC endpoints use bounded bodies, timestamp freshness, status-transition checks, provider delivery identity, payload hashes, mapping eligibility and transactional job enqueue. Durable PostgreSQL verification jobs use leases, retries and terminal error events. Duplicate delivery and conflicting delivery-ID tests pass. Live provider delivery was not tested without accounts. |
| D7 Linear and delivery reliability | Implemented and mock-verified | Linear GraphQL create/update, fixed HTTPS origin, redirect denial, bounded content, stable Argus marker, ambiguous-create reconciliation, and severity-to-native-priority mapping. Outbox retries use capped exponential backoff with bounded deterministic jitter and provider `Retry-After`. Slack/Jira/Linear failed jobs can be requeued through the authenticated API. Cumulative attempts and operator retries are retained. Adapter/API tests cover retries, provider scope, signatures and mapping. No live provider credentials were configured. |
| D9 integration dashboard completion | Implemented and UI-verified | Applications shows Slack, Jira, and Linear health and failed job retry controls. Only safe recent status fields are returned. UI tests, TypeScript build, ESLint and Vite production build pass. |
| D11 PostgreSQL backup and restore | Implemented and restore-drill verified | `scripts/postgres_backup.py` creates an atomic custom-format archive with secret values only in libpq environment variables. Restore check requires an explicitly confirmed, empty disposable database with a strict `argus_restore_check_` name, restores transactionally, applies pending Alembic migrations and verifies core tables/version. Mock tests pass. An actual PostgreSQL 18.4 backup and restore/migration drill succeeded in a local disposable database. Artifact volumes remain separately managed. |
| D12 measured validation | Harnesses and code checks complete, empirical matrix pending | Existing full-run, clean, held-out, mutation, replay, parallel-speedup, and incremental parity tools remain in use. Scorer/selector tests pass. No controlled full-vs-incremental model benchmark or held-out run was performed, so real accuracy, latency and token savings remain unmeasured. |

### Files added or extended in this handoff slice

- Migration `packages/agent/migrations/versions/0009_external_verification_jobs.py` and schema in `packages/agent/src/argus/persistence.py` add webhook-event identity, durable verification jobs, and outbox retry audit counters.
- `packages/agent/src/argus/integrations/webhooks.py`, `linear.py`, and `verification_worker.py` implement signed Jira/Linear callbacks, Linear delivery, and durable fix-verification execution.
- `packages/agent/src/argus/run_store.py`, `packages/agent/src/argus/api/__init__.py`, `.env.example`, and `docker-compose.yml` wire mapping, idempotent enqueue, leases, retry API, statuses, and provider configuration.
- `packages/ui/components/dashboard/outbox-retries.tsx` and `linear-integration-status.tsx` plus the Slack/Jira status components expose delivery retry and Linear health.
- `scripts/postgres_backup.py`, `scripts/postgres_restore_check.py`, `packages/agent/tests/test_postgres_backup.py`, webhook/outbox API tests, and operational docs cover recovery and integration handling.

### Verification record and limits

- Focused integration, webhook, outbox, Linear, migration and backup suite — 43 passed, 3 skipped. Skips are PostgreSQL-only test functions in the SQLite run.
- PostgreSQL 18.4 migrations `0001–0009` plus persistence, webhook, API, and outbox integration coverage — 26 passed. The PostgreSQL server was temporary and loopback-only.
- PostgreSQL backup/restore drill — backup created, restored into a newly provisioned disposable database, Alembic upgraded it to head, and the schema integrity checks passed.
- UI test suite — 18 passed. UI TypeScript/Vite production build and ESLint passed. Build retains the existing advisory that the main JavaScript chunk is over 500 kB.
- Focused Ruff checks, Python compileall, and `git diff --check` passed.
- Broader Python regression stopped after 120 passed and two failures in the Firefox and WebKit launch parametrizations because only Chromium was installed. A separate full attempt then remained in the existing `test_d06_parallel.py::test_parallel_run_finds_exactly_what_the_sequential_run_finds` for over three minutes and was interrupted. The complete suite is therefore not certified green. Run it with Firefox and WebKit installed and investigate the parallel test timing in CI.
- Docker Compose runtime, live Jira/Linear API calls, provider webhooks, and real model-cost/savings benchmarks remain unverified here. The handoff's target-network requirements still need deployment-level egress/IP pinning to close DNS rebinding.
- No model, Jira, or Linear credentials are configured in the current shell or workspace `.env`, and no independent held-out split is available. This is why the empirical and live-provider checks are recorded as pending rather than simulated.

### D8 advanced QA implementation update — 2026-12-16

- [x] Repository audit for the D8 extensions is recorded in [implementation-plan-d8.md](implementation-plan-d8.md). The earlier handoff says these P1/P2 extensions are conditional on core stability, so they are being added as bounded, opt-in capabilities.
- [x] D8.2 axe-core accessibility audit: pinned axe-core 4.14.1 plus license notices; opt-in route audits for discovered public pages; per-run page caps; typed, bounded and redacted rule/target evidence; rule-specific findings through the existing oracle and evidence pipeline; timeouts and incomplete audits are inconclusive. Added Chromium clean/violation/incomplete fixtures, route/budget, oracle and PII-redaction checks. `test_accessibility_audit.py`, `test_a11y.py`, shared contract tests, graph tests, and supervisor oracle tests passed (43 passed). Ruff checks for the changed Python files passed after formatting. Schema and TypeScript contract generation completed.
- [x] D8.6–D8.8 implementation is recorded below. Live-provider and held-out benchmark gates remain pending because provider credentials and independent evaluation data are unavailable.

### D8.1 and Docker runtime update — 2026-12-16

- [x] D8.1 run profiles are implemented through the authenticated API and durable queue. Up to four profiles support Chromium, Firefox, or WebKit with a bounded viewport or pinned Playwright device preset. Profiles are rejected for incremental scans until profile-aware surface baselines exist. Bound cases expand to stable profile-specific IDs under a 400-case cap, and execution plus evidence-gate replay use the same isolated browser/device context. Profile engine/version/viewport/device and profile ID are persisted in evidence, run metadata/state, and run/test events. Generated-plan snapshots remain profile-independent. Profile API, queue serialization, expansion, device emulation/evidence, graph, API, browser-session, and shared-contract regression suite passed (72 passed, 3 cross-engine host-launch cases deselected because Firefox/WebKit are absent on the Windows host). Docker container verification below confirms all three engines do launch in the agent image.
- [x] Full Compose stack now runs. The container's PyPI connection timed out at 5.4 kB/s, and `playwright install --with-deps` required 253 MB of Debian archives after 10 MB of indexes took 5 minutes. Instead of waiting hours for that download path, the agent image now uses the official version-matched Playwright Python image (`v1.63.0-noble`) with the matching browser binaries and system dependencies. Local CPython 3.12 wheels were used to build the agent image offline. Postgres, Redis, sample-app, temporal-rig, agent, and UI are healthy. `/ready` reports database and artifact storage healthy, the UI returns HTTP 200, and Chromium/Firefox/WebKit all launched inside the agent container. Postgres remains bound to host port 5433 because port 5432 is occupied by the host service. The Playwright base image is large (3.47 GB) but avoids repeat network downloads during local operation.
- [x] D8.6–D8.8 core implementation is complete, including the MCP stdio interface and bounded hypothesis/source-location support. Browser-backed host verification and raw Source Map v3 parsing remain limited as described in the completion pass below.

### D8.3 visual baseline comparison — 2026-12-16

- [x] Added `VisualBaselineIdentity`, create/compare API contracts, generated JSON schemas and TypeScript types. Identity includes application/deployment, query-free route/state key, profile, browser build, viewport/device, locale/timezone, color scheme, animation policy, and full-page capture mode.
- [x] Added `VisualBaselineStore` with atomic immutable creation, opaque identity digests, metadata that omits raw route/application/deployment identifiers, PNG size/dimension/pixel caps, deterministic RGBA changed-pixel ratio/bounds, and retrievable/deletable diff artifacts. Comparison uses strict identity and image-dimension matching. Corrupt/missing/drifted inputs return `INELIGIBLE`; visual candidates do not create Findings.
- [x] Added authenticated baseline create/delete, compare, and diff get/delete API routes, operator documentation, and tests for identical images, controlled pixel changes, identity drift, corrupt images, dimension mismatch, concurrent creation, immutability, metadata privacy, path validation, auth, and API lifecycle.
- [x] `test_visual_baselines.py` plus the API suite excluding its unrelated real-browser run passed: 45 passed, 1 deselected. Contract generation check passed. Baseline, contract, and test Ruff checks passed. API module lint has pre-existing broad-exception warning(s), so its targeted check suppresses those existing codes. The rebuilt container is healthy, and a live API create/compare/diff-download/delete smoke test passed.
- [ ] Graph cases do not automatically capture/compare screenshots yet. Use the operator-driven API described in `HOW_TO_RUN.md`; automatic per-case visual assertions are follow-up scope.

### D8.4 bounded hosted visual inspection — 2026-12-16

- [x] Added an opt-in hosted VLM route only for canvas, video, and cross-origin-frame surfaces. The request is capped at 2 MiB and 2.1 MP. The model call has one-call and 4,096-total-token budgets, a 512-token output cap, and a 20-second timeout. Images are sent only when an authenticated operator explicitly invokes the endpoint and enables the feature flag.
- [x] Added a `VisualHypothesis` result with provider/model, profile/deployment identity digest, confidence, supporting/contradicting observations, token usage, and estimated cost where available. Prompt directs the model to treat visible page text as untrusted data and report only observations. The result cannot create Findings or change bug state.
- [x] Routing/default/provider configuration and failure behavior are tested. Hosted tier tests use a fake gateway, not paid live-provider credentials.
- [ ] Local SigLIP/local VLM weights and automatic screenshot routing from graph cases remain excluded. The hosted API is a separate, explicit action. No live provider call was made.

### D8.5 adaptive augmentation groundwork — 2026-12-16

- [x] Added an opt-in, single-pass route-reachability augmenter for captured, unauthenticated, same-origin graph states. Stable IDs and existing route coverage suppress duplicates. Candidate count is capped at three, and query/fragment data is removed before case creation. Disabled by default with `ARGUS_ADAPTIVE_CASES=0`.
- [x] Wired the augmenter into graph binding and added tests for uncovered-route generation, auth/cross-origin/capture exclusions, idempotence, and caps. `test_adaptive.py` and `test_graph.py` passed (6 passed). Ruff checks passed.
- [ ] Full D8.5 remains incomplete. Model-driven augmentation from failed cases, persisted high-risk history, existing model/run-budget usage, post-pass convergence/no-progress handling, and deployment-scoped history are not implemented yet. The current route augmenter is a bounded deterministic fallback only.
- [x] Combined visual baseline, visual inspection, and API regression suite passed: 57 passed, 1 browser-backed real-run test deselected because the Windows host browser binary is absent. Contract generation and focused Ruff checks passed. Compose rebuild and disabled-by-default endpoint smoke test passed.

### D8.5 bounded adaptive augmentation — 2026-12-16

- [x] Added a post-normal-test LangGraph phase that performs at most one adaptive planning round, then joins the ordinary oracle/gate/report path. The existing cheap-tier gateway, per-run call/token budgets, rate limits, and cancellation are reused.
- [x] Eligible routes are captured, unauthenticated, same-origin routes with no passing test. The model sees only opaque route IDs and failed action names, never raw paths, page text, test input values, or failure output. Its schema restricts route selection to enumerated IDs. Locally Argus converts results to stable test IDs and fixed `goto` plus `assert` steps. At most three cases run total, including profiles.
- [x] Added no-coverage-gap, same-origin/public filtering, stable dedupe, route allowlist, cap, model-error fallback, normal-pass preservation, one-round stop, and end-to-end graph tests. Adaptive cases and summary are persisted separately, included in final coverage/report/export, and excluded from reusable generated-plan snapshots.
- [x] Ruff passed and adaptive plus graph tests passed: 12 passed. The fixture graph attempts browser-based PDF export, which logs a non-fatal error because the Windows host Chromium binary is absent. The Docker agent image has Chromium installed. No live model call was made.

### D8.8 MCP interface support slice — 2026-12-16

- [x] Added the official MCP Python SDK dependency and `argus mcp serve` stdio command. The server calls the running Argus HTTP API with the existing bearer token, so API validation, target policy, durable queueing, and run lifecycle behavior remain centralized.
- [x] Exposed health, application/deployment listing, run listing/details/report summaries, registered-deployment run creation, and run cancellation. Run creation cannot accept a caller-supplied URL. Inputs, page sizes, report text, and API responses are bounded, and report/run outputs omit local artifact paths.
- [x] Added protocol tests and [interface-support.md](interface-support.md), plus host configuration instructions in [HOW_TO_RUN.md](HOW_TO_RUN.md). The supported transport is local stdio. Remote Streamable HTTP and per-user OAuth remain unsupported.
- [x] Installed MCP SDK 2.0.1 in the local `.venv`. The MCP suite passed 8 tests, including a real stdio subprocess handshake, tool call, and shutdown. Ruff and compileall passed. Existing API regressions passed 32 cases when the one browser-launch-dependent real-run test was deselected, and the authenticated API contract test passed separately. The unfiltered API suite has 1 failure because the Windows host lacks the Playwright browser binary; this failure occurs when that pre-existing browser test starts a run.

### Engineering choices

- Kept the separate Jira and Linear adapters and used the existing provider-aware outbox worker as the shared delivery boundary. This avoids introducing an extra abstraction layer for two adapters.
- Kept PostgreSQL as the only durable job/event coordination authority. Redis remains disposable cache state, with no additional lock subsystem.
- Did not claim D12 measured savings from synthetic or mock inputs. The next validation step is a controlled live full/incremental benchmark on the same deployment, followed by an independently held-out evaluation when available.

## Release validation follow-up

The dependency-ordered release plan is [implementation-plan-release-validation.md](implementation-plan-release-validation.md). Work is underway. The local Compose defect was corrected by removing the unused empty `ui.build.args` key. `docker compose config --quiet` now passes. Container builds and health checks remain unverified because Docker Desktop's Linux engine is stopped.

- Playwright browser installation was attempted for Firefox and WebKit using the repository's ignored `.tmp/playwright-browsers` cache. Both downloads failed because the environment could not resolve `cdn.playwright.dev` or its fallback download host. Chromium-backed browser-session test passed (1 passed). The unfiltered browser-session module remains 2 failed, 6 passed, with failures limited to missing Firefox/WebKit executables.
- API suite with Chromium available passed (29 passed). Four existing FastAPI lifecycle deprecation warnings remain.
- Benchmark harness/scorer tests passed (32 passed). They validate offline scoring and parity gates, not live-model results.
- `benchmarks/scripts/classes_report.py --check` passed. The catalog has 70 bug classes, with 24 proven, 45 built-unproven, and 1 planned. No scored benchmark run is available, consistent with the missing credentials and independent held-out data.
- Parallel parity module tests excluding its real-app parity case passed (9 passed, 1 deselected). The isolated real-app parity case completed successfully on a rerun in 281.55 seconds (1 passed). Its event log shows 72 sequential browser cases followed by the four-worker run. Faulthandler stacks during the run showed the graph still awaiting the current browser case in `LiveTester._run`; event-log counters confirmed steady progress. The initial diagnostic attempt was interrupted before completion. This is a long test, not a reproducible deadlock, and no execution code was changed.
- Jira/Linear live acceptance, real model benchmark and held-out evaluation remain blocked by absent credentials and dataset. These were not simulated.
- Full Compose app runtime, retention schedule specifics, artifact-volume restore, and network-level egress/IP pinning remain outstanding. PostgreSQL, Redis, and sample target service health is now verified. Operations owns exact retention/encryption/offsite settings under the current runbook. The D8 P1/P2 advanced QA extensions remain deferred pending scope and acceptance criteria from the handoff.
- Docker Desktop was launched from its per-user installation using the elevated local session. `docker info` reports Docker 29.8.1 and `docker compose config --quiet` passes. The UI image initially failed because host pnpm junctions were copied into the Linux build, then because the Dockerfile omitted root fixture JSON imports. Added a scoped root `.dockerignore` and copied `fixtures/` into `packages/ui/Dockerfile`. The UI, sample-app, and temporal-rig images now build successfully. The host already runs PostgreSQL on port 5432, so Compose now exposes its database through configurable `ARGUS_COMPOSE_POSTGRES_HOST_PORT`; the local ignored `.env` sets this to port 5433 without interrupting the host service. PostgreSQL is healthy, Redis responds `PONG`, and both sample target health checks pass. Alembic migrations `0001–0009` applied to the Compose PostgreSQL instance, which reports migration `0009_external_verification_jobs` and 16 public tables.
- Container PyPI downloads timed out, so Linux wheels for the agent were fetched into an ignored temporary cache via the host connection. Offline dependency installation succeeded. The agent image then entered `playwright install --with-deps chromium firefox webkit`, which fetched 10.1 MB of Debian metadata in nearly five minutes and began a 253 MB package install before the build was stopped. Browser binaries still need downloading afterward. The agent and UI services were not started, so the complete application stack is not yet healthy. `packages/agent/Dockerfile` now gives pip build steps an inherited 120-second timeout with bounded retries.

### D8.6–D8.8 completion pass — 2026-12-16

- [x] D8.6 added named-role requests with credential-name references, separate role-scoped crawl nodes and cases, isolated login/test contexts, sanitized per-role outcomes, and in-memory-only browser storage state. The crawler no longer writes storage-state JSON into run artifacts, graph snapshots scrub known credential values, and role-scoped screenshots/replays are disabled. If a checkpoint resumes without the ephemeral role session, the tester can authenticate again. Role expansion, two-role state isolation, missing-credential handling, input validation, and sanitized graph contracts have unit coverage.
- [x] D8.7 added per-run `offline`, `3g`, and deterministic `race` profiles. Race testing requires an explicit disposable-state attestation. The guard enforces fixed action/value pairs, at most 20 fault actions per run, and a 30-second active fault window. Profile labels are included in fault action events. The existing isolated per-case browser-context teardown restores network state on completion and cancellation.
- [x] D8.8 added evidence-labelled causal hypotheses to accepted bug reports, with confidence and bounded supporting/contradicting references. Exact deployment and source revision matching gates optional source locations. The report UI and Markdown export state that the cause is a hypothesis. MCP's supported local stdio contract remains documented in the interface matrix.
- [x] JSON schemas and TypeScript contracts regenerated, and schema check passed. Python compileall passed. Feature-focused tests passed, with 23 contract/role/hypothesis/deployment/graph tests and 101 safety tests. The API suite excluding its browser-launch scenario passed (32 passed, 1 deselected). UI TypeScript check, production build, and 18 UI unit tests passed.
- [ ] Browser-backed crawler, fault cleanup, and real API scenarios could not be executed because the local Playwright Chromium executable is absent and Docker Engine is unavailable in this session. An earlier browser installation attempt failed when the download hosts could not resolve.
- [ ] The supplied source-map input is a bounded pre-resolved generated-to-source line manifest. Argus does not parse raw Source Map v3 VLQ mappings. Optional test-data seeding hooks and role editing through the UI were left out of this pass.

### D8.6–D8.8 verification refresh — 2026-12-16

- [x] Role, hypothesis, deployment, and graph tests passed: 27 passed, 1 browser-profile case deselected. Safety tests passed: 100 passed, 4 browser-launch cases deselected. API tests passed: 32 passed, 1 existing real-browser run deselected. Generated schema check, Python compileall, UI TypeScript check, Vite production build, and 18 UI tests passed.
- [ ] Local Chromium-backed safety cases remain unverified because the Windows Playwright executable is absent. Docker-backed browser verification could not be used in this session because access to the Docker Desktop engine pipe was denied. This is an environment access failure rather than a test assertion failure.
- [x] The earlier completion pass's recorded counts are superseded by this refresh. No files outside the repository workspace were changed, and no commit was created.

### Oculus Actions lint follow-up — 2026-12-16

- The first hosted Actions job stopped at Ruff before the test and schema steps. It identified a missing `json` import in `agents/adaptive.py` and a broad exception handler in queued verification handling. Added the import and documented the intentional error-to-inconclusive boundary with a targeted Ruff suppression. The backend Ruff command now passes locally.
- Adaptive and verification lifecycle tests passed (11 passed), the verification API test passed (1 passed), schema generation check passed, and Python compileall passed. Hosted CI has not yet rerun on the fix commit.

### Oculus Actions backend follow-up — 2026-12-16

- The hosted run for `0742585` passed UI build, lint, tests, Python compileall, Ruff, and skeleton smoke. Its full backend suite completed with 56 failures, 1,102 passes, and 4 skips. Failures were traced to `.test` network targets being rejected under the strengthened target policy, fault-injection tests missing explicit run authorization, navigation policy rejections bypassing the audit callback, a POSIX directory-rename race in visual baseline publication, and a test assertion that still expected the old Compose port form.
- Fixed the affected local tests to use loopback test URLs, explicitly register fault profiles and disposable-state attestation, and release cached guards between reused run IDs. Live playbook generation now omits offline and throttled-network checks unless the matching fault profile was authorized. Target-policy denials now use the audit path, visual baseline publication normalizes the concurrent-winner error, and the Compose assertion matches its loopback-bound port.
- Local verification passed for Ruff, the live playbook and visual baseline modules (20 passed), the targeted red-team report test (1 passed), and the injection-hint safety test (1 passed). API integration tests and broader safety/fault runs passed their non-browser cases. Browser-backed cases could not launch locally because this Windows environment lacks Playwright Chromium. A new hosted run is required to validate those paths.
- The hosted backend job reached 89% but hit its 40-minute job timeout before printing the final report. It showed two failures in `test_safety.py` before cancellation, without the failure summary needed to identify them. Raised the job limit to 60 minutes so the next run can complete and provide actionable diagnostics.
- The completed 60-minute run finished in 36m 49s with 1,157 passed, 4 skipped, and two failures. Both failures were log-capture assertions after prior tests had changed shared logging state. The safety tests now temporarily enable the `argus.safety` logger and global warning delivery while capturing those expected messages, then restore the prior settings. Both tests pass locally in isolation. Hosted verification is pending.
- The follow-up run for `436228d` passed all CI jobs. Backend tests completed with 1,159 passed and 4 skipped, and `make check-schemas` passed. UI build, lint, tests, and skeleton smoke also passed.

### Oculus clean-history import — 2026-12-17

- Reinitialized the local checkout after confirming its working tree was clean and the recreated Oculus remote had no refs. Added local Git identity `EmberFalls <aaryan.patil.professional@gmail.com>` and configured the new `origin` remote.
- Created a dependency-ordered phased import plan in [`project-notes/REINITIALIZATION_PLAN.md`](../project-notes/REINITIALIZATION_PLAN.md). The new history uses one author and committer. `UPSTREAM_ATTRIBUTION.md` documents the imported source and original contributors without co-author trailers.
- `.gitignore` was committed first. `.env` remains ignored and untracked. Generated Python `egg-info` metadata was discovered during staging, excluded, and added to the ignore rules.
- The prior local history contained 63 commits, including upstream contributions. It was replaced locally as requested. The sample app's self-signed localhost certificate remains because it is an explicitly documented demo asset, not a production credential.
- Completed the full-tree and commit-metadata audit, then pushed `main` to `https://github.com/EmberFalls/Oculus`. The pushed history contains 14 phased commits authored and committed by `EmberFalls <aaryan.patil.professional@gmail.com>`.
- The Compose project was initially shut down with persistent volumes retained. It was later restarted so the user could view the frontend. Docker Desktop and the project containers remain running, and the localhost dashboard tab was closed on request.

### MCP coding-agent diagnostic context — 2026-12-17

- Added read-only `get_bug_report_context(run_id, report_id)` and `get_bug_report_artifact(run_id, report_id, artifact_id)` MCP tools. Context selects a single report from the requested run and associates gate/verification results through the report's finding identity.
- Context includes bounded ordered steps and failed-step details, browser/viewport/profile metadata, run target/source identity when exposed, hypothesis/source-location status, accessibility summaries, and capped console/network failures. Event totals and truncation are explicit, with a 96 KB total context response budget.
- Artifact IDs are restricted to `playwright_repro` and `dom_replay`. Their paths are derived from the matched report and validated against fixed run-scoped path patterns. Reproductions return at most 64 KB of redacted text. Replays are reduced to sanitized JSON and capped at 64 KB. Existing authenticated API routes and the API client's 1 MB response ceiling are retained.
- Sensitive URL query values, common inline credentials, and Windows host paths are redacted. Headers, request/response bodies, browser storage, and cookies are excluded. Application-derived content is labeled untrusted. Source locations remain hypotheses unless the report already carries a valid matched location.
- Verification passed for `packages/agent/tests/test_mcp_server.py` (17 passed), including an MCP-to-authenticated-FastAPI integration test that reads a real seeded report, Playwright reproduction, and gzip DOM replay. Focused report/replay/artifact API tests passed (6 passed, 27 deselected), as did Ruff, MCP-package compileall, and `git diff --check`.
- A post-implementation audit found that replay metadata without a top-level events array could exceed the 64 KB response cap. The replay reducer now trims arbitrarily shaped JSON until the byte budget is met and reports truncation. A large-Unicode regression test covers the case.
