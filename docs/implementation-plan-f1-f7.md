# Oculus F1–F7 Implementation Plan

This plan follows the user's seven-item list from the preceding conversation. The inline feature list in the latest request was still a placeholder, so the feature IDs below preserve that prior list:

1. F1 — Application editing and deployment records
2. F2 — Target security hardening (redirect, private-network, and authorization checks)
3. F3 — Redis caching with versioning and invalidation
4. F4 — Dependency-aware regression selection and benchmarks
5. F5 — Durable runs and schedules, deployment triggers, and recovery
6. F6 — Evidence-based fix verification with true resolve/reopen
7. F7 — First developer integration: Slack notifications with durable delivery and deduplication

The repo already has PostgreSQL-backed application/run/bug history, Alembic migrations, in-process run execution, filesystem artifacts, a deterministic browser action guard, a conservative full-test selector, CLI repro verification, and a React dashboard. This plan extends those seams. PostgreSQL remains the authoritative product database; Redis is an optional derived-data cache only.

## Dependency order

Implementation order: **F2 → F1 → F3 → F4 → F5 → F6 → F7**.

- F2 must precede exposing application target edits or accepting deployment URLs. One target policy must guard app registration/update, run start, redirects, and browser requests.
- F1 provides immutable deployment identity and application revision values consumed by cache keys, incremental baselines, queued jobs, and integrations.
- F3 follows F1 so cache keys can include the deployment and application spec revision. It must never be the source of truth for runs or evidence.
- F4 uses deployment identity and surface history; safe selection requires complete dependency evidence and a full-run fallback.
- F5 moves run execution out of the API process and establishes durable leases/schedules. F7 delivery depends on this worker lifecycle.
- F6 persists verification attempts and state transitions against known bug/application/deployment history.
- F7 writes an outbox event transactionally with bug lifecycle events and delivers it through the durable worker.

## F1 — Application editing and deployment records

**Files and exact changes**

- `packages/shared/src/oculus_contracts/models.py`: add `UpdateApplicationRequest` with optional-but-validated patch fields; add `DeploymentCreateRequest` and `DeploymentSummary`; extend `ApplicationSummary` with revision/current deployment metadata without breaking existing response consumers.
- `scripts/generate_schemas.py` and `packages/shared/schemas/*.schema.json`: generate and check schemas for the new contracts.
- `packages/agent/src/oculus/persistence.py`: declare immutable `application_deployments` (`id`, `application_id`, unique deployment key, target URL, environment, source/build metadata, created timestamp); add application revision/updated timestamp if not already present; add nullable deployment reference on new runs as needed.
- `packages/agent/src/oculus/migrations/versions/0003_application_deployments.py` (revision must be rebased on actual current Alembic head): create/index deployment records and nullable run link; downgrade cleanly.
- `packages/agent/src/oculus/run_store.py`: add transactional `update_application`, `record_deployment`, `get_deployment`, and `list_deployments`; increment application revision only for effective changes; make deployment creation idempotent; allow legacy runs without a deployment.
- `packages/agent/src/oculus/api/__init__.py`: add authenticated `PATCH /applications/{application_id}` and `POST/GET /applications/{application_id}/deployments`; use the shared target policy before writes; capture a consistent application/deployment snapshot when creating a run.
- `packages/ui/lib/api.ts`, `packages/ui/components/dashboard/applications-screen.tsx`, and matching UI tests: edit target/spec/critical paths; list and register deployments; show validation and current revision.
- `packages/agent/tests/test_persistent_store.py`, `test_persistence_migrations.py`, `test_api.py`, plus focused UI tests: update, revision, deployment replay, and API behavior.

**Edge cases:** empty patch; explicit clear of optional fields; unchanged update; duplicate deployment webhook/retry; concurrent update and run creation; URL scope changes; old runs with no deployment; invalid or secret-bearing metadata; deployment key reuse with conflicting target/build metadata.

## F2 — Target security hardening

**Files and exact changes**

- New `packages/agent/src/oculus/safety/target_policy.py`: canonicalize URL (scheme, IDNA hostname, port, credentials, path boundaries, IPv4/IPv6 literals); enforce configured domain and registered-application scope; resolve all A/AAAA answers and reject loopback/private/link-local/multicast/reserved addresses unless an explicit local-development policy allows them; validate every redirect hop; expose injectable resolver and policy decisions for deterministic tests.
- `packages/agent/src/oculus/api/__init__.py`: replace `_validate_target` hostname-only checks with the policy service at application creation/update, deployment record, run start, and any replay/verification endpoint accepting a URL.
- `packages/agent/src/oculus/safety/guard.py` and `packages/agent/src/oculus/browser/session.py`: install request/navigation policy on browser contexts so redirects, popups, subresources, and script-driven navigations are checked; abort disallowed requests and record a safe denial reason. Use pinned/validated connection behavior where Playwright supports it; explicitly avoid claiming DNS rebinding protection if connection pinning cannot be made reliable.
- `packages/agent/src/oculus/config.py`, `.env.example`, and security docs: add explicit local target policy configuration, default deny for unsafe destinations in deployed mode.
- Tests: new `packages/agent/tests/test_target_policy.py`; extend `test_safety.py`, `test_browser_session.py`, and `test_api.py` for IPv4/IPv6, malformed/encoded hosts, mixed DNS answers, redirects, credentials, path escape, and allowed local fixtures with mocked resolver.

**Edge cases:** DNS returns both safe and unsafe addresses; DNS changes after validation; redirect chain leaves scope; host suffix confusion; trailing dot/case/IDNA normalization; IPv4-mapped IPv6 and noncanonical numeric IPs; browser popup or subresource; tests running localhost; DNS timeout or no answers. Fail closed for unknown network destinations; keep local testing explicit.

## F3 — Redis caching with versioning and invalidation

**Files and exact changes**

- `packages/agent/pyproject.toml`: add a maintained async Redis client dependency.
- `packages/agent/src/oculus/config.py` and `.env.example`: add Redis URL, namespace/schema version, and bounded TTL settings.
- New `packages/agent/src/oculus/cache.py`: implement typed async cache-aside `get/set/delete` with JSON validation, namespaced versioned keys, expiry, and graceful bypass on backend failure; expose counters for hit/miss/invalid/bypass.
- `docker-compose.yml`: add Redis service, health check, and agent dependency/configuration; Redis remains non-authoritative and optional for local development.
- `packages/agent/src/oculus/api/__init__.py` and `run_store.py`: invalidate or naturally version out derived entries after app/spec/deployment writes; do not cache bug state, run state, artifacts, or evidence.
- `packages/agent/tests/test_cache.py`, API/store tests, and deployment docs: fake-client unit tests plus optional Redis integration instructions.

**Edge cases:** unavailable Redis, corrupt payload, TTL expiry, schema namespace bump, application isolation, concurrent cache miss, stale deployment key, Redis restart, and a cache hit never being interpreted as test execution or QA proof.

## F4 — Dependency-aware regression selection and benchmarks

**Files and exact changes**

- `packages/shared/src/oculus_contracts/models.py`: extend `TestCase` with optional route/API/component dependency metadata and add a validated selection summary/reason contract; regenerate schema JSON and TypeScript contract declarations as applicable.
- `packages/agent/src/oculus/incremental.py`: implement dependency graph normalization and impact closure over changed UI surfaces, route/API/component dependencies, app critical paths, and mandatory security cases; return selected IDs plus completeness/fallback reasons. No evidence or incomplete/unknown dependency data means full run.
- `packages/agent/src/oculus/graph/build.py`: refine `select()` and `dispatch_tests()` to consume the analysis, preserve mandatory/critical cases, and report skipped cases distinctly from executed cases.
- `packages/agent/src/oculus/run_store.py` and `persistence.py` only if needed: bind snapshots and selection summary to app revision/deployment ID; never promote an incomplete capture into a trusted baseline.
- `packages/ui/lib/selection-analysis.ts`, `packages/ui/components/run/selection-summary.tsx`, and run screens: present why a case was selected or why the run fell back to full coverage.
- `packages/agent/tests/test_incremental.py`, `test_graph.py`, shared contract tests, and `benchmarks/scripts/` + `docs/benchmark.md`: graph and fallback tests; benchmark run duration/case savings alongside bug detection and full-run comparison.

**Edge cases:** absent baseline; incomplete or stale capture; route deletion; auth role changes; backend-only deployment; unknown dependency; dependency cycles; critical/security override; deployment mismatch; selector output contains unknown IDs; a benchmark appears faster only because it missed a relevant bug. Full-run fallback is the correctness floor.

## F5 — Durable runs, schedules, deployment triggers, and recovery

**Files and exact changes**

- `packages/agent/src/oculus/persistence.py` and next Alembic migration after the actual current head: add durable `run_jobs` lease/attempt/idempotency fields or queue table, plus `schedules`; preserve existing `qa_runs` API/history.
- `packages/agent/src/oculus/run_store.py`: atomic PostgreSQL claim with `FOR UPDATE SKIP LOCKED`, lease heartbeat/renewal, retry/reclaim, schedule CRUD/claim/advance, cancel/complete acknowledgements, and deployment-trigger dedupe; require PostgreSQL for product worker coordination.
- New `packages/agent/src/oculus/worker.py`: claim and execute stable run IDs, resume available checkpoints, recover expired leases, and safely fail/requeue if checkpoint data is absent or corrupt; do not double-complete a job.
- `packages/agent/src/oculus/api/__init__.py`: replace process-local `asyncio.create_task` ownership in `RunService.start` with durable enqueue; startup readiness checks PostgreSQL and starts only appropriate worker/scheduler services; add schedule and deployment-trigger routes; cancellation signals durable worker state.
- `packages/agent/src/oculus/config.py`, `docker-compose.yml`, `packages/agent/Dockerfile`, CLI entrypoint, and deployment docs: worker/scheduler process role and health/readiness.
- New worker/store/API tests: lease expiry, duplicate enqueue, crash recovery, cancellation, schedule timezone/DST, and unavailable/corrupt checkpoint. Use PostgreSQL integration tests for locking semantics.

**Edge cases:** worker crash before/after claim; duplicate delivery; crash between run insert and queue insert; expired lease with old worker still alive; cancellation during retry; checkpoint missing/corrupt; overlapping jobs; schedule DST gap/repeated hour; deployment trigger replay; database unavailable. PostgreSQL transactions and idempotent stable IDs are authoritative.

## F6 — Evidence-based fix verification and true resolve/reopen

**Files and exact changes**

- `packages/agent/src/oculus/persistence.py` and next migration: add `bug_verifications` recording bug, application/deployment, run/repro identity, PASS/FAIL/ERROR, evidence reference/hash, bounded output, timestamps, and actor; use `bugs.last_verified_at` only for a successful verification.
- `packages/agent/src/oculus/run_store.py`: add `record_verification` and atomic lifecycle transition; PASS resolves only when target/deployment/repro evidence matches policy; FAIL reopens or leaves open; ERROR changes no lifecycle state; recurrence creates an auditable reopen event.
- `packages/agent/src/oculus/reporter/repro.py` and `packages/agent/src/oculus/cli.py`: share repro outcome normalization and persist when run/application context is supplied; keep standalone CLI behavior compatible.
- `packages/agent/src/oculus/api/__init__.py`: add verification request/status/history endpoint; bound execution and output; route target through F2 policy.
- `packages/ui/components/dashboard/bugs-screen.tsx` and API client: add verify action, attempts/evidence timeline, and current status.
- New `test_fix_verification.py` plus API/store/UI tests and docs: success, continuing failure/reopen, infra error, stale/wrong target, recurrence race, output redaction.

**Edge cases:** PASS for wrong deployment; stale or missing repro; flaky repro; FAIL versus ERROR semantics; duplicate concurrent verification; new occurrence races with resolution; preserve prior successful `last_verified_at`; prevent logs/secrets from being exposed.

## F7 — Slack notifications with durable delivery and deduplication

**Files and exact changes**

- `packages/agent/src/oculus/persistence.py` and migration `0006_slack_outbox`: add `integration_outbox` with unique dedupe key, payload, attempts, lease, retry time, last safe error, and delivered timestamp. Keep the webhook in environment configuration rather than adding a persisted integration-secret table.
- `packages/agent/src/oculus/run_store.py`: enqueue a Slack notification in the same transaction as relevant bug event creation/status transition; implement atomic claim/ack/retry/dead-letter and application/provider/event dedupe.
- New `packages/agent/src/oculus/integrations/slack.py`: async HTTPS Slack adapter with secret redaction, bounded/sanitized message formatting, timeouts, `Retry-After`, and error classification.
- `packages/agent/src/oculus/integrations/outbox_worker.py`: deliver outbox items outside database transactions with backoff and lease recovery; document at-least-once semantics because a remote Slack success followed by worker crash can duplicate without provider idempotency.
- `packages/agent/src/oculus/config.py`, `.env.example`, `docker-compose.yml`, `packages/agent/src/oculus/api/__init__.py`, the applications dashboard, and docs: configure delivery without returning secret values; expose read-only delivery health to authenticated API clients.
- Integration/store/API tests use mocked HTTP and local migration coverage for atomic enqueue, dedupe, retries, 429, permanent errors, and worker acknowledgement. PostgreSQL locking/outbox integration remains an environment-dependent acceptance check.

**Edge cases:** 429/Retry-After, timeout, worker crash after send before ack, invalid/revoked secret, duplicate bug occurrence, message injection/mentions, oversized evidence, integration disabled mid-retry, and outbox growth. No network request occurs while a DB transaction is open.

## Shared files, conflicts, and sequencing controls

| Shared surface | Features | Control |
| --- | --- | --- |
| `persistence.py`, Alembic versions, `run_store.py` | F1, F4, F5, F6, F7 | One migration per completed feature in dependency order; migration head checked before each addition; store functions isolated and transaction ownership documented. |
| `api/__init__.py` and target policy | F1, F2, F5, F6, F7 | F2 establishes the single URL-policy interface first; later routes call it instead of duplicating checks. |
| Shared contracts and generated schemas | F1, F4, F5, F6 | Add version-compatible optional fields; regenerate and run schema consistency checks immediately per feature. |
| `graph/build.py`, `incremental.py`, selection UI | F3, F4 | F3 exposes cache interface only; F4 is the only phase that changes selection semantics. |
| Worker lifecycle | F5, F7 | F5 owns durable run claims; F7 uses a separate outbox worker with the same PostgreSQL lease/recovery model and its own adapter lifecycle. |
| Applications and bugs UI/API client | F1, F6, F7 | Add one feature's controls at a time and keep API contracts backward compatible. |

## Acceptance and verification criteria

- Every phase adds focused unit/store/API/UI tests and updates `docs/implementation-progress.md` before moving on.
- PostgreSQL migration and transactional tests pass; no SQLite product worker/cache/integration path is introduced.
- F2 denies unsafe URLs and redirects with deterministic mocked DNS tests while allowing explicitly configured local fixtures.
- F1 updates are revisioned and deployment creation is immutable/idempotent.
- F3 cache failure never prevents a full correct QA run and cache keys vary by app/deployment/spec/cache schema.
- F4 selects the transitive dependency closure, always includes mandatory coverage, and falls back to full selection whenever proof is incomplete; benchmark reports both savings and detection parity.
- F5 jobs survive API process restart, duplicate delivery is idempotent, expired leases recover, and schedules use explicit timezone semantics.
- F6 only valid evidence-backed PASS resolves; FAIL reopens; ERROR leaves lifecycle unchanged; each attempt is auditable.
- F7 event enqueue is atomic with bug events, retries are bounded/observable, and credentials never appear in reads/logs.
- Final audit maps every plan bullet to implementation and tests; run focused checks per phase and the available full test/build/lint suites, recording environment-limited checks clearly.
