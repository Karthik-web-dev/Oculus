# Project progress

This is a concise handoff snapshot. The chronological record and exact test history are maintained in [`docs/implementation-progress.md`](../docs/implementation-progress.md).

## Current implementation

The repository includes the Oculus agent API and dashboard, PostgreSQL persistence and Alembic migrations, durable run and integration workers, incremental selection, Slack/Jira/Linear integrations, PostgreSQL backup and restore-check scripts, MCP stdio support, run profiles, accessibility checks, visual-baseline and hosted-visual inspection APIs, adaptive case augmentation, role-aware workflows, bounded fault campaigns, and evidence-labelled cause hypotheses.

## Recent D8.6–D8.8 verification

- Role, hypothesis, deployment, and graph tests passed with 27 passed and 1 browser-profile case deselected.
- Safety tests passed with 100 passed and 4 browser-launch cases deselected.
- API tests passed with 32 passed and 1 browser-backed run deselected.
- UI tests passed with 18 passed. TypeScript checking and a Vite production build passed.
- Schema generation check, Python compileall, focused Ruff import/undefined-name checks, and `git diff --check` passed.

The current Windows session could not launch local Chromium because its Playwright binary is missing. Docker engine access was denied in this session. Earlier PostgreSQL migration and backup/restore drills are recorded in the main progress document.

## CI Ruff follow-up — 2026-12-16

The first Actions run on Oculus stopped at Ruff before tests or schema checks ran. Ruff reported a missing `json` import in adaptive planning and flagged a broad exception handler that deliberately records an infrastructure failure as an inconclusive verification result. The import is now present, and the intentional exception boundary has a narrow Ruff suppression with its safety rationale. The complete backend Ruff command passed locally. Adaptive, verification lifecycle, and verification API tests passed (11 passed plus 1 API case). Contract schema check and Python compileall passed. A fresh GitHub Actions run is still needed to verify the hosted CI result.

The first hosted rerun fixed lint and UI checks, then exposed 56 backend test failures. The main clusters were loopback test targets blocked by target policy, absent authorization for tests that intentionally inject network faults, missing audit records for target-policy rejections, and a concurrent visual-baseline publication race on POSIX. Browser-based failures were also reviewed against the exact hosted logs. These fixes are in the local follow-up batch. Ruff passes locally, 20 live-playbook and visual-baseline tests pass, and the targeted red-team and safety tests pass. The available Windows environment has no Playwright Chromium executable, so browser-backed checks remain for hosted CI.

The next hosted run passed UI build, lint, tests, Python compileall, Ruff, and smoke checks. Its backend test command reached 89% and was canceled at the configured 40-minute job limit. Two safety-test failures appeared without their end-of-suite tracebacks. The CI agent timeout is now 60 minutes to allow a complete diagnostic run.

The completed run then finished in 36 minutes 49 seconds with 1,157 passed, 4 skipped, and two failures. Both failures were log-capture assertions in `test_safety.py` after shared logging state changes from preceding tests. The assertions now use a fixture that temporarily enables the relevant logger and restores the prior global logging state afterward. Both tests pass locally. Hosted verification is pending.

Hosted CI for commit `436228d` is green. Backend tests passed (1,159 passed, 4 skipped), schema checks passed, and the UI build/lint/tests and skeleton smoke job passed.

## Clean Git import — 2026-12-17

- Reinitialized the local repository after confirming the working tree was clean and the recreated Oculus remote was empty. The local Git identity is `EmberFalls <aaryan.patil.professional@gmail.com>`.
- Added a 14-commit phased import plan and an upstream attribution note. All new commits use only the account above, with no co-author trailers. The original source history included other contributors and is documented in `UPSTREAM_ATTRIBUTION.md`.
- The ignore rules keep `.env`, caches, and build output out of commits. Generated Python `egg-info` metadata was caught during staging and excluded. The localhost-only demo TLS key is kept with the sample app.
- The full tree and commit metadata were audited, and `main` was pushed to `https://github.com/EmberFalls/Oculus`. The pushed history contains 14 phased commits authored and committed by `EmberFalls <aaryan.patil.professional@gmail.com>`.
- The Compose project was initially shut down with persistent volumes retained, then restarted so the user could view the frontend. Docker Desktop and project containers remain running. The localhost dashboard tab has since been closed on request.

## MCP diagnostic context — 2026-12-17

- Added read-only MCP tools for per-report diagnostic context and selected report artifacts. Report lookups are run-scoped, output is bounded/redacted, and artifact retrieval uses only validated references already attached to the matched report.
- Focused verification passed: MCP server tests (17 passed, including a real MCP-to-FastAPI report/reproduction/replay integration), report/replay/artifact API tests (6 passed, 27 deselected), Ruff, Python compileall, and `git diff --check`.
- A verification audit found and fixed a replay-output size edge case for large Unicode metadata. A regression test confirms the sanitized replay remains within the 64 KB cap.
- The implementation and documentation were pushed in commit `5c985d4`. The untracked brief `docs/mcp-coding-agent-diagnostic-context-report.md` was left out of that commit.

## Hackathon release hardening — 2026-12-17

- Added a standalone asyncio HTTP proxy for browser and public HTTP egress. It rejects mixed/private/reserved DNS answers, pins outbound sockets to validated numeric addresses, allows only public ports 80/443, and permits the exact Compose demo targets at their fixed ports. The listener requires an allowlisted client IP and rejects unauthorized peers before parsing requests.
- Docker Compose now puts the agent on internal-only networks and gives external routing only to the source-restricted proxy sidecar. The internal networks blocked host-published ports, so a fixed-upstream host-ingress Nginx service now restores localhost UI, API, sample-app, temporal-rig, and PostgreSQL access without putting the agent on an externally routed network. The existing six-service stack was recreated while preserving named volumes. Every service is healthy, host routes respond, and agent readiness reports PostgreSQL/artifact storage healthy. Chromium inside the actual agent container fetched the public test page and internal sample target (HTTP 200) and received HTTP 400 for the metadata IP. A separate source-IP test confirmed other containers cannot use the egress proxy.
- Added `scripts/artifact_archive.py` for atomic artifact backups and safe restore checks into empty disposable directories. Its tests cover nested files, overwrite protection, path traversal, links, and malformed archives. A Docker named-volume backup/restore round-trip also passed, and its temporary volumes were removed. The recommended baseline is daily paired backups, 30-day retention, 24-hour RPO, four-hour RTO, and monthly restore drills. These are proposed operations defaults, with encryption and off-site storage delegated to the selected protected destination.
- Focused local verification passed: proxy/archive/auth/proxy-wiring checks (57 passed, 2 skipped, 8 browser-engine tests deselected), provider adapter/outbox tests (45 passed, 1 PostgreSQL-dependent test skipped), Ruff, compileall, `docker compose config --quiet`, and `git diff --check`. The new agent image built through the existing ignored offline wheelhouse. A standard online build stalled during package retrieval. The live provider acceptance remains blocked because no Slack/Jira/Linear sandbox credentials or destinations are configured. Latest-revision GitHub Actions status could not be retrieved in this network session.

## S3 CI and test closure — 2026-12-23

- Hosted GitHub Actions CI on `main` (`10590da`, run `51110396082`) passed all jobs (`skeleton-smoke`, `ui`, and `agent`), and open PR runs (`#12`, `#13`) also passed.
- Local schema verification (`python scripts/generate_schemas.py --check`) and `compileall` passed; `ruff`, `pytest`, and `pnpm` UI checks were environment-blocked in this session. Full CI browser coverage requires `playwright install --with-deps chromium firefox webkit`, PostgreSQL tests require a disposable PostgreSQL service, and live external provider/model paths remain unverified without sandbox credentials.

## Release status

Core implementation is substantial, but the repository is not certified by a complete, clean multi-browser and live-provider release matrix. Remaining work is listed in [IMPLEMENTATION_LEFT.md](IMPLEMENTATION_LEFT.md). Do not treat mocked provider tests as live acceptance or offline benchmark harness tests as measured model savings.

## Sprint S2 & S5 documentation and demo-path verification — 2026-12-22

- Verified clean-start setup from the shared baseline (`10590da`) on macOS (Python 3.13.3, Node.js 22.20.0, pnpm 11.25.0): offline walking skeleton (`oculus --stubs`, `oculus run --stubs`), schema drift check (`scripts/generate_schemas.py --check`), backend Ruff, shared contract tests (30 passed), frontend lint/tests (18 passed)/production build, and `docker compose config --quiet` all passed.
- Verified the live-browser recorded-model `demo-shop` journey including planted bug `SH-03` (`OCULUS_ALLOW_PRIVATE_TARGETS=1 oculus replay play demo-shop --speed 0`), which completed in 177 s with 0 missing model answers, 24 verified bug reports (including P0 `SH-03`: *"The page says it worked, but POST /api/orders failed (HTTP 500)"*), 24 exported Playwright repro tests, 76 gzipped DOM replays, and 1,777 run events.
- Updated `docs/HOW_TO_RUN.md`, `README.md`, and added `docs/submission-copy.md` with verified setup instructions, `SH-03` demo runbook, architecture/stack inventory, AI and tool disclosures, and honest limitations for Devpost assembly (docs-only changes; no application code modified).

## Oculus submission scope handoff

- Recorded the reported November 15 project start and organizer permission in [the scope note](HACKATHON_SCOPE_AND_ELIGIBILITY.md). The organizer evidence link remains outstanding.
- The frozen demo is the locally reproducible SH-03 journey using recorded model responses. Person B reported clean-start validation in issue #3.
- Person B acknowledged the scope in issue #2. Confirm the remaining teammates' acknowledgements before closing that issue.
