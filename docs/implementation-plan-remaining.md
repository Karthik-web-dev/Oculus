# Remaining handoff implementation plan

Last updated: 2026-12-16

This plan compares the current working tree with `D1–D12` in `OCULUS_CODEX_IMPLEMENTATION_HANDOFF.md`. The handoff itself is the product specification. Scope follows its P0 release guidance. P1/P2 expansions are listed as deferred rather than represented as complete.

## Repository findings

- D1 and core D3–D6 are substantially implemented. PostgreSQL/Alembic persists application, deployment, run, bug, occurrence, verification, job, schedule, snapshot and outbox state. Incremental selection is conservative. Manual verification resolves or reopens from real verification outcomes.
- D2 uses Redis for invalidatable plan/surface cache data. PostgreSQL leases, row locks and `SKIP LOCKED` coordinate durable jobs. A separate Redis lock is not needed for an existing operation and would create a second lock authority.
- D7 has Slack and Jira outbound delivery through transactional outbox workers. There is no operator retry endpoint, no Linear adapter, and no inbound signed issue-resolution callback.
- D9 contains application, bug, schedule, integration status and run-comparison views. Failed integration jobs cannot be retried from the API/UI.
- D10 has bearer and browser-session auth, target policy, webhook signatures and environment-only provider secrets. Transport-level egress/DNS pinning is still a deployment boundary and remains an explicit production prerequisite.
- D11 has Compose, migrations, health/readiness checks and a persistent artifact volume. A reproducible PostgreSQL backup/restore procedure and a verified restore check are missing.
- D12 has benchmark harnesses and parity-gated comparisons. The controlled experiment results are not yet measured/published. Do not synthesize benchmark results.

## Dependency-ordered phases

### Phase A — Durable inbound delivery identity and verification enqueue

Files to modify or create:

- `packages/agent/src/oculus/persistence.py` — add `integration_webhook_events`, unique by `(provider, delivery_id)`, and durable `verification_jobs`. Store hashes and identifiers only, never raw payloads or signatures.
- `packages/agent/migrations/versions/0009_external_verification_jobs.py` — add both tables, provider/delivery and verification-trigger uniqueness, indexes, and a `manual_retry_count` outbox audit column.
- `packages/agent/src/oculus/run_store.py` — add transactional event acceptance, provider-to-bug mapping lookup, idempotent pending-verification enqueue, and lease/recovery methods for verification jobs. Reuse existing verification completion semantics.
- `packages/agent/src/oculus/verification_worker.py` — claim/heartbeat/retry durable verification jobs and call a shared verification executor.
- `packages/agent/src/oculus/config.py` — add environment-only Jira/Linear webhook secrets. Keep provider freshness tolerances and the 128 KiB body limit as reviewed constants in the webhook boundary to avoid adding tuning settings for two providers.
- `packages/agent/src/oculus/integrations/webhooks.py` — verify Jira `X-Hub-Signature` and Linear raw-body HMAC, timestamp freshness and delivery identifiers.
- `packages/agent/src/oculus/api/__init__.py` — add provider webhook routes with bounded raw-body streaming, strict event/status validation, mapped-issue scope checks and immediate acknowledgement after durable enqueue. Keep manual verification synchronous for backward compatibility.
- `packages/agent/tests/test_integration_webhooks.py`, `test_persistence_migrations.py`, `test_fix_verification.py` — signature, stale/replay, duplicate, unmapped issue, wrong transition, concurrent delivery, and verification enqueue coverage.
- `.env.example`, `docs/HOW_TO_RUN.md`, `docs/architecture.md` — secrets, registration guidance, retry behavior and loop prevention.

Edge cases include duplicate/reordered events, unknown status names, unmapped issue IDs, disabled integrations, stale timestamps, signature changes from JSON reserialization, concurrent redelivery, and Oculus-originated updates. Verification is requested only for a mapped issue transitioning to a configured resolved state. Existing pending/verified bugs are not enqueued again for the same delivery.

### Phase B — Operator-visible outbox retry and Linear issue provider

Files to modify or create:

- `packages/agent/src/oculus/persistence.py` and migration `0009` if needed — provider-specific external issue mappings and retry audit fields. Keep uniqueness scoped by provider/project/application/bug.
- `packages/agent/src/oculus/integrations/outbox_worker.py` — retain the existing narrow asynchronous delivery callback contract for provider adapters. A separate provider base class is optional and was not introduced because the existing worker already provides the common lease/retry boundary.
- `packages/agent/src/oculus/integrations/linear.py` — implement Linear GraphQL create/update/search with bounded requests, no redirects, token redaction, stable Oculus marker, severity-to-priority mapping and ambiguous-create reconciliation.
- `packages/agent/src/oculus/integrations/outbox_worker.py` — provider-aware delivery, retry, dead-letter and manual-requeue behavior with job ID/provider validation and attempt audit.
- `packages/agent/src/oculus/run_store.py`, `api/__init__.py` — authenticated integration retry endpoint, with bounded retries and no direct delivery in request handling.
- `packages/agent/tests/test_linear_adapter.py`, `test_integration_outbox.py`, `test_api.py` — mock GraphQL, malformed/error/rate-limit responses, ambiguous create, dedupe, scopes and retry permissions.
- `.env.example`, `docker-compose.yml`, docs — Linear environment configuration and setup.

Edge cases include GraphQL HTTP 200 with an `errors` array, rate limiting, network timeout after successful creation, duplicate stable markers, malformed IDs, stale mapping, failed/dead-letter rows, already-running delivery, and repeated operator retries. API calls only enqueue or reset eligible rows; the worker performs remote calls.

### Phase C — Dashboard delivery controls

Files to modify:

- `packages/agent/src/oculus/api/__init__.py` — return safe outbox job identifiers and retry eligibility without payloads or secrets.
- `packages/ui/lib/api.ts`, `packages/ui/components/dashboard/{jira-integration-status,slack-integration-status}.tsx`, `Workspace.tsx`, `packages/ui/src/styles/dashboard.css` — show failed/retryable counts, last safe error, and an authenticated manual retry action with pending/success/error states.
- UI/API tests — status redaction, retry action states, double-click/repeated retry, and permanent-error handling.

Do not add credential editing/storage in the browser. Provider secrets remain environment-only in this release, consistent with D10's secret-reference rule.

### Phase D — PostgreSQL backup and restore runbook

Files to create or modify:

- `scripts/postgres_backup.py` — invoke `pg_dump --format=custom`, validate the output header/size, use atomic temporary output then rename, refuse overwrite unless explicitly requested, and never log connection credentials.
- `scripts/postgres_restore_check.py` — restore into a caller-specified disposable database, run migrations/read-only integrity checks, and clearly require a non-production target.
- `docs/HOW_TO_RUN.md`, `docs/architecture.md` — backup retention responsibility, restore procedure, artifact volume backup boundary, recovery point expectations and disaster-recovery limitations.
- `packages/agent/tests/test_postgres_backup.py` — command construction, error exit, atomicity, overwrite refusal, secret-safe diagnostics using fake executables.

The scripts will not delete production data, drop an existing database or silently replace a backup. Full restore validation requires a running PostgreSQL service.

### Phase E — Measured release validation

- Reuse `benchmarks/scripts/run_benchmark.py`, `incremental_benchmark.py`, clean-build checks and existing fixtures instead of creating a second benchmark harness.
- Run the available smoke matrix for clean, repeated, changed/unknown, cache-failure, duplicate bug, verification and provider-retry paths.
- Record exact commands, environment, trial counts, unavailable live/held-out experiments and observed values in `docs/implementation-progress.md`.
- Do not claim held-out, Jira/Linear live, Docker, or real cost/reduction results without actually running those conditions.

## Shared state and conflict controls

- Phases A/B share SQLAlchemy schema, migrations, event idempotency and `run_store.py`. Add the schema contract first, then one provider and callback at a time.
- Phases B/C share outbox state and integration status APIs. Route handlers only enqueue retry intent. Workers own provider delivery.
- No phase introduces Redis job locks. PostgreSQL remains the sole durable job-claim and inbound-event idempotency authority.
- Existing unrelated workspace changes are preserved. No commits, pushes, real external issue changes, destructive production restores, or credentials are performed.

## Acceptance checklist

- [x] Signed issue-resolution callbacks reject malformed, stale, unauthenticated, oversized and duplicate events and enqueue one verification only for a mapped resolved issue. SQLite API/unit suite and PostgreSQL event persistence checks pass.
- [x] Jira and Linear issue creation/update use stable mappings, bounded safe fields, transient/permanent classification and ambiguous-create reconciliation. Mock provider tests pass; live accounts were not configured.
- [x] Failed outbox jobs can be retried through an authenticated API/UI path, with attempt audit and no synchronous delivery. Only rows currently failed are eligible.
- [x] Backup creation is atomic and secret-safe. Restore validates an empty disposable target, restores transactionally, runs Alembic upgrades and checks core schema. A local PostgreSQL 18.4 restore drill passed.
- [x] Focused backend/API/UI tests, Ruff, TypeScript, lint, build and `git diff --check` pass.
- [x] Progress notes distinguish implemented, verified, live-unverified and deferred work. D12 real controlled benchmark and P1/P2 expansion remain explicitly outstanding.

## Implementation status and decisions

Completed phases A–D. No new generic provider base class was added. Jira and Linear have separate provider adapters while the durable `OutboxWorker` provides their common claim, retry, lease, and acknowledgement behavior. PostgreSQL is the sole durable coordination authority, so no second Redis lock system was added. Phase E reuses the existing benchmark tools. The real controlled benchmark matrix was not run because no model provider credentials or independent held-out split were available.

Verification was completed on a disposable PostgreSQL 18.4 cluster using migrations through `0009`. See `docs/implementation-progress.md` for test counts and remaining production prerequisites.
