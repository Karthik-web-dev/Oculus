# Oculus release completion plan

Last updated: 2026-12-16

This plan covers the outstanding verification and production-readiness items recorded in [implementation-progress.md](implementation-progress.md) and [implementation-plan-remaining.md](implementation-plan-remaining.md). PostgreSQL stays the persistence target. Existing implementation is preserved unless a check reveals a scoped defect.

## Repository and environment findings

- Python/TypeScript feature work and PostgreSQL migration/restore verification are already recorded as complete in the progress log. The remaining gaps are primarily end-to-end validation and a few deployment/product scope items.
- Playwright 1.63.0 is installed with Chromium in `.tmp/playwright-browsers`. Firefox and WebKit are absent, which explains two engine-launch failures.
- `docker-compose.yml` has an empty `services.ui.build.args` value. `docker compose config --quiet` fails because Compose requires a mapping there.
- Docker CLI 29.8.1 exists, but the Docker Desktop Linux engine is stopped. Compose can be validated statically after the YAML correction. Container build and runtime checks require the engine.
- The broad Python run previously passed 120 tests before Firefox/WebKit failures. A separate run remained in the real-app parallel parity case for over three minutes. The case needs isolated timing and a stack trace before deciding whether a code change is justified.
- Live Jira/Linear and model benchmark conditions are unavailable without provider/model credentials and a held-out dataset. No empirical benchmark results will be inferred from mocks.
- Browser target DNS rebinding requires network-level egress enforcement. The application-level target policy does not pin the address used by the browser connection.
- D8 product extensions are still deferred. The implementation handoff should be consulted to turn those descriptions into acceptance criteria before expanding product scope.

## Dependency-ordered work

### R1 — Restore reproducible browser test coverage

Files to modify: no source changes expected. If install instructions need to be made repeatable, update `docs/HOW_TO_RUN.md` and `.github/workflows/*` only after verifying the existing CI configuration.

Actions: install the Playwright-matched Firefox and WebKit browsers into the repository's ignored `.tmp/playwright-browsers` cache; run `packages/agent/tests/test_browser_session.py` with Chromium, Firefox, and WebKit; run the browser-dependent API security coverage; record installed versions and exact results in `docs/implementation-progress.md`.

Edge cases: browser download/network failure, cache path mismatch, platform-specific WebKit startup dependencies, and tests requiring Linux-only packages. Do not weaken engine coverage by silently deselecting cases.

Acceptance: all browser-session launch/security cases pass on all three supported engines, or each environment-specific failure is isolated and documented with a reproducible cause.

### R2 — Diagnose parallel-run parity duration

Files to modify: initially none. If a deterministic defect is found, limit code/test edits to the failing execution path and `packages/agent/tests/test_d06_parallel.py`.

Actions: inspect `oculus.graph.parity.run_pipeline` and its fixtures; run only `test_parallel_run_finds_exactly_what_the_sequential_run_finds` with verbose timing and faulthandler; compare a one-worker and four-worker execution; fix only a proven hang or excessive wait, preserving symptom parity.

Edge cases: shared app state between sequential and parallel runs, HTTP server shutdown, browser worker cleanup, synthetic LLM delays, and test timeouts masking a deadlock.

Acceptance: the isolated test completes deterministically within the project test budget, finds identical results for one and four workers, and does not leave worker threads/processes behind.

### R3 — Make Compose configuration valid and verify runtime when available

Files to modify: `docker-compose.yml` for the invalid empty UI build-args map and configurable PostgreSQL host port; `.env.example` to document the port override; `.dockerignore` to exclude host dependencies/caches from Linux build contexts; `packages/ui/Dockerfile` to include root fixture assets imported by UI sources; `packages/agent/Dockerfile` to use bounded package-download retries; `docs/implementation-progress.md` for exact verification results. Deployment docs only if runtime validation exposes a concrete configuration gap.

Actions: remove the unused empty `args:` key; run `docker compose config --quiet`; when a Docker engine is available, build, start, inspect health/readiness, exercise the UI-to-agent path, and stop services without deleting named volumes.

Edge cases: environment-variable interpolation, startup migrations, healthcheck startup order, unavailable sample app dependencies, persistent volume preservation, and the local-only default PostgreSQL password.

Acceptance: Compose parses and interpolates successfully. Runtime acceptance requires healthy Postgres/Redis/agent/UI services and a successful API/UI smoke check. Never claim runtime success while the engine is unavailable. Production requires overriding local default credentials.

### R4 — Live Jira/Linear integration acceptance

Files to modify: no application code expected unless a reproducible provider contract defect is found. Record setup and exact outcomes in `docs/implementation-progress.md`; use existing integration test modules.

Actions: with sandbox Jira and Linear credentials and a disposable project, validate issue create/update, severity/priority mapping, inbound signed resolution callback, duplicate delivery behavior, transient retry, operator retry, and secret-safe status. Use a dedicated test project and clean up only test issues created by the run.

Edge cases: provider rate limits, duplicate/out-of-order callbacks, malformed provider payloads, network timeout after remote success, and credentials with insufficient scopes.

Acceptance: each live flow is observed end to end with safe logs and no duplicate issue or verification job. Without sandbox credentials, retain the existing mock-test evidence and mark this item blocked, not complete.

### R5 — Controlled benchmark and held-out evaluation

Files to modify: `docs/benchmark.md` and `docs/implementation-progress.md` only when measured results exist; reuse existing `benchmarks/scripts/run_benchmark.py`, `incremental_benchmark.py`, scorer and fixtures.

Actions: first validate benchmark configuration, class reports, parity gates, and scorer tests locally. For empirical claims, collect repeated full-vs-incremental runs over the same known deployment, then run against an independent held-out split. Capture environment, trial count, costs, latency, case reduction, and bug-detection parity.

Edge cases: dataset leakage, changed deployment between paired runs, flaky target, partial/budget-limited runs, unknown surfaces, and incomplete bug history. Ineligible runs must produce unknown metrics rather than savings claims.

Acceptance: scripts and scorer checks pass locally. Any claimed measured outcome must include reproducible commands, dataset identity, trial count, uncertainty/variation, and parity evidence. Missing model credentials or held-out cases keeps the empirical claim pending.

### R6 — Close browser egress/DNS rebinding deployment boundary

Files to modify: only after selecting and verifying the deployment enforcement point. Candidate scope is `docker-compose.yml`, a narrowly scoped network egress policy/proxy configuration, and security documentation/tests. Do not add a second in-process DNS/lock abstraction.

Actions: document the current DNS resolution/connect race and determine the supported production deployment boundary. Enforce deny-by-default outbound access for the browser process, allow only approved destination ports, and ensure resolved addresses are checked at the actual connection boundary. Add a reproducible test that changes DNS answers between validation and connection and proves private/metadata destinations remain unreachable.

Edge cases: IPv4/IPv6, DNS rebinding, redirects, CNAME chains, proxy bypass, metadata addresses, browser subprocesses, and developer local-target mode. Existing private-target opt-in must not permit metadata or link-local access.

Acceptance: the actual browser network path cannot reach disallowed/private/metadata addresses even when DNS changes between policy check and connect. Until enforced and tested in the chosen deployment, retain this as an explicit production prerequisite.

### R7 — Complete operational recovery policy

Files to modify: `docs/HOW_TO_RUN.md`, `docs/architecture.md`, and `docs/implementation-progress.md`. Modify scripts only if this review finds a concrete omission in `scripts/postgres_backup.py` or `scripts/postgres_restore_check.py`.

Actions: define an operator-owned retention schedule, encryption and offsite-copy responsibility, restore cadence/RPO/RTO target, and separate artifact-volume backup/retention. Validate documented commands against a disposable PostgreSQL instance and preserve the existing successful restore-drill record.

Edge cases: secrets in logs or archives, backup overwrite, partial artifact/database recovery, WAL/PITR assumptions, expired backups, and production restore targets.

Acceptance: runbook names the owner/configuration boundary for retention, encryption, offsite storage, database recovery, and artifact recovery, and a disposable restore procedure is executable. Do not add automated deletion or production restore behavior without a concrete operational requirement.

### R8 — Scope remaining D8 product work

Files to modify: `docs/implementation-plan-remaining.md` and a follow-up implementation plan after re-reading the D8 requirements in `OCULUS_CODEX_IMPLEMENTATION_HANDOFF.md`. Product code is not changed during validation planning.

Actions: enumerate each D8 capability and its P1/P2 priority from the handoff, compare it with repository behavior, define acceptance criteria and dependencies, then implement only in a separately dependency-ordered phase after validation blockers are resolved.

Edge cases: duplicate scope with existing dashboard/schedule/verification capabilities, vague acceptance criteria, and features that require external providers or deployment infrastructure.

Acceptance: every D8 item is explicitly classified implemented, partially implemented, deferred, or blocked, with a testable criterion and no implied completion based on neighboring capabilities.

## Shared state and conflict controls

- `docs/implementation-progress.md` is the shared record updated by every work item. Log commands, counts, environment limitations, and unresolved failures without rewriting prior evidence.
- `docker-compose.yml` is shared by the Compose correction and any future network policy. Complete the parse fix before touching network rules.
- Browser cache/environment settings are shared by the browser engine checks and parallel parity test. Keep engine installation and test runs sequential to avoid browser-download or profile contention.
- Benchmark documentation is updated only from measured runs. Mock-provider tests cannot satisfy live-provider or cost claims.
- No provider writes, destructive restore, volume deletion, commits, or pushes are included.

## Execution status

- [x] R1 Browser engines and cross-engine tests in the container. Windows-host Firefox/WebKit launch checks remain environment-limited.
- [x] R2 Isolated parallel parity timing
- [x] R3 Compose parse correction and static validation
- [ ] R4 Live Jira/Linear acceptance
- [ ] R5 Controlled benchmark and held-out evaluation
- [x] R6 Compose network boundary was applied to the full running stack. Actual Chromium public access, internal sample-app access, metadata denial, unauthorized-peer rejection, and blocked direct egress were verified. The fixed-upstream host-ingress service preserves loopback ports without attaching the agent to an external network. Standalone deployments still need an equivalent enforced boundary.
- [ ] R7 Retention/recovery baseline and artifact archive/restore-check code are in place. File tests and a Docker named-volume round-trip passed. The selected destination's encryption, off-site copy, lifecycle policy, and full service recovery drill remain operational acceptance items.
- [ ] R8 D8 scope classification and follow-up plan

R1 and R3 runtime acceptance are complete in the Docker agent image as recorded in the verified runtime update below. The Windows-host browser binaries are separate from the container engine install.
R5 offline scorer tests and bug-class catalog validation are complete. Live benchmark trials and independent held-out evaluation remain blocked by the missing model credentials and held-out dataset. R4 live provider acceptance remains blocked by missing sandbox credentials and destinations.

### Verified runtime and D8 update — 2026-12-16

- R1 is complete in the container runtime. Agent uses the official Playwright Python image pinned to `v1.63.0-noble`; Chromium, Firefox, and WebKit launched successfully inside it. Windows-host tests still lack Firefox/WebKit executables, so the host cross-engine parametrizations remain environment-limited.
- R3 is complete. All six Compose services are healthy. Agent readiness reports PostgreSQL and artifact storage healthy, UI returns HTTP 200, and Alembic is current through revision `0009_external_verification_jobs`. Compose exposes PostgreSQL on host port 5433 because the host's 5432 is occupied. The running agent image was built with a temporary ignored Linux wheelhouse because the container PyPI path timed out. `packages/agent/Dockerfile` now uses the version-matched Playwright image and avoids redundant browser/apt installation. A clean build still requires registry/PyPI access, with a longer pip timeout configured.
- D8.1 and D8.2 are implemented and tested. Follow-up D8 work is authorized and tracked in `implementation-plan-d8.md`. D8.3–D8.8 remain unfinished.
- R4 and R5 remain blocked by missing live provider credentials and held-out benchmark data. R6 network-level DNS pinning and R7 artifact retention/recovery policy remain deployment/operations work.

### Hackathon hardening follow-up — 2026-12-17

- R6 now has a tested address-validating proxy, Playwright proxy wiring, Compose internal-network isolation, and a source-IP allowlist. The proxy image and isolated Chromium/proxy runtime checks passed. The source allowlist is scoped to the agent's static control-network address; if the configured subnet overlaps another host network, change the subnet and both static addresses together. The currently running full Compose project was not recreated with the new network topology.
- R7 now includes `scripts/artifact_archive.py`, safe path/type validation, overwrite protection, and disposable restore checks. Focused archive tests and a Docker named-volume round trip passed. The backup baseline is daily paired PostgreSQL/artifact archives, 30-day retention, 24-hour RPO, four-hour RTO, and monthly restore drills. These are recommended defaults pending the deployment operator's requirements. Off-site encryption, lifecycle enforcement, and full service recovery still depend on the selected infrastructure.
