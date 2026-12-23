# D8 advanced QA completion plan

Last updated: 2026-12-16

This plan expands the deferred P1/P2 work in section 12 of `OCULUS_CODEX_IMPLEMENTATION_HANDOFF.md`. Existing D8 core work is preserved. The handoff explicitly makes these extensions conditional on core stability, so each phase remains independently testable and optional features stay opt-in.

## Current implementation audit

The core graph already preserves LLM-guided exploration with deterministic crawler fallback, semantic parsing/binding, deterministic browser execution, worker fan-out, nine registered oracles, evidence capture/replay/gating, Red Team review, within-run finding deduplication, flaky filtering, Playwright export, and coverage reporting. Existing regression coverage is distributed across `test_explorer_*`, `test_d06_parallel.py`, `test_oracles.py`, `test_supervisor_oracles.py`, `test_evidence_gate.py`, `test_temporal_oracles.py`, and `test_exporter.py`.

Advanced capability status from code inspection:

- Adaptive exploration is budgeted, and incremental selection uses dependencies and previous surface fingerprints. There is no feedback loop that creates cases specifically from uncovered surfaces, prior failures, and historical risk.
- One optional authentication bootstrap exists. Named roles, isolated role state, safe credential references, and role-specific coverage are absent.
- Accessibility inspection captures a semantic accessibility snapshot/catalog. It does not run a vetted WCAG rules engine such as axe-core.
- Vision tier files are extension-point docstrings. There is no baseline store, image comparator, cache, multimodal adapter, or visual evidence contract.
- Browser engines and viewports can be selected in lower-level APIs/configuration. There is no run-level browser/viewport/device matrix with explicit isolation and per-profile cache provenance.
- Action guards, target restrictions, bounded offline/throttle actions, and temporal oracles exist. Broad race/fault campaigns and an explicit per-run fault-profile permission contract are absent. DNS-to-connect pinning is separately tracked as deployment network enforcement.
- Deduplication exposes causal grouping helpers. It does not make evidence-backed source localization claims. The CLI and API are implemented. MCP support now exists as a local stdio server that calls the authenticated API. Remote Streamable HTTP MCP and per-user OAuth scopes are not implemented.

## Dependency-ordered implementation phases

### D8.1 — Run-profile contract and isolation

Files to create/modify: `packages/shared/src/oculus_contracts/models.py`, schemas under `packages/shared/schemas/`, `scripts/generate_schemas.py`, generated `packages/ui/lib/generated/contracts.ts`, `packages/agent/src/oculus/api/__init__.py`, `packages/agent/src/oculus/browser/session.py`, `packages/agent/src/oculus/config.py`, `packages/agent/src/oculus/incremental.py`, and contract/API/browser tests.

Changes: add a bounded, validated optional profile list for browser engine, viewport, and device preset; default to the existing single-profile behavior. Give each profile a stable ID and include it in evidence/run summaries. Cache and baseline keys must include browser engine/version, viewport, device emulation, locale/timezone, and deployment. Do not run profile combinations that exceed a configured case/time budget.

Edge cases: duplicate profiles, unsupported engine, impossible dimensions, conflicting desktop/mobile options, missing local browser binary, profile-specific navigation failures, resumed runs with changed matrix, and cache collisions across browser versions.

Acceptance: old single-profile requests behave identically. Invalid or over-budget matrices fail validation before browsing. Profile artifacts and cache entries remain isolated, and coverage labels identify the profile that produced them.

### D8.2 — Vetted accessibility audit

Files to create/modify: package a pinned axe-core asset under `packages/agent/src/oculus/evidence/vendor/`, `packages/agent/pyproject.toml` package data if required, new `packages/agent/src/oculus/oracles/accessibility.py`, `packages/agent/src/oculus/oracles/__init__.py`, `packages/agent/src/oculus/agents/tester.py` or the focused audit runner, accessibility tests, generated schema/contracts only if the existing `Finding`/`Evidence` model cannot represent rule IDs and affected nodes safely, and operator docs.

Changes: run axe-core only on explicit opt-in or selected authorized pages, record rule ID, impact, WCAG tags, page route, bounded affected-node details, and screenshot/evidence references. Deduplicate by stable rule/page/target signature. Preserve semantic-catalog results as a separate source. Do not include form values or credential material in node summaries.

Edge cases: inaccessible frames, shadow DOM, canvas-only content, axe execution timeout, unsupported rules, duplicate nodes, sensitive labels, and violations that disappear after navigation.

Acceptance: deterministic fixtures cover violations and a clean page. Timeout/unsupported regions are reported as inconclusive, never clean. Sensitive values are absent from artifacts, and generated findings pass the existing evidence gate before becoming bugs.

### D8.3 — Deterministic visual baseline comparison

Files to create/modify: `packages/agent/src/oculus/vision/tier0_hash.py`, `packages/agent/src/oculus/vision/state_cache.py`, `packages/agent/src/oculus/vision/triggers.py`, new baseline/comparison module under `packages/agent/src/oculus/vision/`, `packages/agent/pyproject.toml`, `packages/agent/src/oculus/config.py`, artifact layout helpers, focused visual tests, and `docs/HOW_TO_RUN.md`.

Changes: add explicit baseline capture, immutable metadata, same-environment lookup, normalized RGBA pixel comparison, and bounded PNG dimensions/bytes. A baseline is keyed by the authorized application/deployment, route/state identifier, browser build, profile, viewport/device, color scheme, locale/timezone, and capture options. Baseline creation is an explicit operator action. The API returns candidates only. A mismatch is not an accepted bug until a separate replay/verification confirms it.

Edge cases: missing/corrupt baseline, browser/viewport drift, animation, unstable regions, cross-origin frames, fonts, color profile, PNG decode failure, excessive diff size, and concurrent baseline creation.

Acceptance: same-environment identical screenshots pass; a controlled pixel change produces a reproducible diff; environment mismatch returns unknown/ineligible; baselines cannot be silently overwritten; visual candidates remain separate from deterministic oracle evidence.

### D8.4 — Multimodal visual inspection tiers

Files to create/modify: `packages/agent/src/oculus/vision/tier1_siglip.py`, `tier2_local_vlm.py`, `tier3_hosted_vlm.py`, `classifier.py`, `triggers.py`, `state_cache.py`, `packages/agent/src/oculus/config.py`, `packages/agent/src/oculus/models.py` or a narrow vision client module, typed evidence/finding contracts, tests, and cost/privacy documentation.

Changes: implement an opt-in hosted `vlm` tier through the existing OpenAI-compatible gateway for canvas, video, and cross-origin-frame screenshots that semantic DOM checks cannot cover. Keep outputs in a separate hypothesis contract with provider/model, identity digest, confidence, supporting/contradicting observations, token usage, and estimated cost. Bound image size, megapixels, output tokens, call count, and timeout. Do not convert hypotheses to findings or lifecycle updates. Keep ordinary runs local/deterministic while disabled.

Edge cases: missing model asset/credentials, timeout/rate limit, unsafe prompt text on the page, image size/cost budget, contradictory tiers, cache staleness, and a visual hypothesis that cannot be reproduced.

Acceptance: unit tests cover routing and failure behavior. Missing/failed optional tiers never fail ordinary runs. No multimodal statement is represented as confirmed without independent evidence, and secrets or full page text never enter the prompt/artifact by default.

### D8.5 — Bounded adaptive case augmentation

Files to create/modify: new `packages/agent/src/oculus/agents/adaptive.py`, `packages/agent/src/oculus/graph/build.py`, coverage report/state helpers, `packages/agent/src/oculus/models.py` budget use, tests for generation/graph convergence, and architecture/benchmark docs.

Changes: after a normal bounded pass, derive candidates only from explicit uncovered surfaces, failed cases, and persisted high-risk history. Reuse the existing model gateway, safety policy, case validation, selector, and run budgets. Limit rounds, cases, tokens, and no-progress retries. Preserve the full scan fallback and deterministic crawler when optional generation fails.

Edge cases: candidate duplicate/ID collision, malformed model output, no uncovered surface, recurring no-progress, previous failure from another deployment, permission-sensitive action, partial prior run, and budget exhaustion.

Acceptance: an offline fixture shows a new case only for an uncovered surface, avoids duplicates, stops at every configured cap, and does not mix history across applications/deployments. Model failure falls back safely without changing existing selected cases.

### D8.6 — Role-aware authenticated workflows

Files to create/modify: contracts/schemas and generated types, `packages/agent/src/oculus/config.py`, `packages/agent/src/oculus/agents/explorer_crawler.py`, `packages/agent/src/oculus/browser/session.py`, credential-reference handling, artifact redaction, API/UI application setup if exposed, tests, and security/runbook docs.

Changes: add named role profiles with secret references, isolated browser contexts/storage state, optional test-data namespace/setup hook, and role-scoped assertions. Credentials remain environment/secret-store references and are never persisted into runs, snapshots, logs, or screenshots. Keep the existing single authenticated bootstrap as a compatibility path.

Edge cases: partial role config, role credential unavailable, state leakage through shared context/cache, role name collision, teardown failure, and screenshots containing credentials.

Acceptance: two roles retain isolated cookies/storage and seeded data. Missing secrets fail that role as inconclusive/configuration error without leaking values. Existing unauthenticated and single-auth tests remain unchanged.

### D8.7 — Authorized race/fault campaign controls

Files to create/modify: `packages/agent/src/oculus/safety/guard.py`, `packages/agent/src/oculus/agents/tester.py`, explicit run/profile contract and API validation, `packages/agent/src/oculus/oracles/temporal.py`, tests, and security docs.

Changes: define a fixed per-run allowlist for fault profiles and maximum duration/action count. Reuse existing offline and network-throttle actions where possible. Add only deterministic race schedules that run against explicitly authorized targets and disposable test state. Never expose arbitrary network interception or production fault injection.

Edge cases: cancellation during delay, browser crash, target not allowlisted, test state not disposable, worker races, un-restored offline/throttle state, and timeout after mutation.

Acceptance: every injected fault is logged with profile and bounded timing. Guard rejects unapproved targets/profiles before action. Cleanup restores normal network state even on cancellation. Temporal findings require the existing Red Team/evidence confirmation.

### D8.8 — P2 evidence-labelled explanations and interface matrix

Files to create/modify: `packages/agent/src/oculus/reporter/deduplicator.py`, report contracts/UI, CLI/API contract tests, `packages/agent/src/oculus/mcp/server.py`, `packages/agent/src/oculus/cli.py`, `packages/agent/pyproject.toml`, documentation, and focused report/interface tests. The interface matrix must distinguish supported local MCP stdio from unsupported remote MCP HTTP.

Changes: expose source-localization only when deployment/source maps are explicitly supplied and tied to the scanned deployment. Otherwise label likely root cause as a hypothesis and show supporting/contradicting evidence. Document supported MCP/CLI/API interfaces and run a contract smoke matrix. Keep high-cost vision tiers opt-in, separately budgeted, and separately reported.

Edge cases: stale source map, deployment mismatch, multiple plausible causes, absent evidence, cost cap, and interface-version drift.

Acceptance: unsupported causal certainty is never emitted. Interface checks cover auth, contract version, error shape, and safe shutdown. Expensive tier cost is visible and disabled by default.

## Shared state and sequencing controls

- D8.1 profile identity is the prerequisite for cross-browser isolation, deterministic visual baselines, and reliable visual cache keys.
- D8.2 accessibility findings and D8.3 visual candidates use the existing evidence gate but remain separate finding sources.
- D8.4 model hypotheses and D8.8 causal hypotheses can never directly resolve/reopen bugs.
- D8.5 augmentation reuses run budgets and safety controls; it does not create a second planner or queue.
- D8.6 touches credentials and browser state. It must not share persisted role state or cache across roles.
- D8.7 must not add generic fault injection; use explicit pre-approved bounded profiles only.
- The Docker agent build and live provider/benchmark checks remain independent environment gates recorded in `implementation-plan-release-validation.md`.

## Progress

- [x] Repository and handoff D8 audit completed with three read-only review passes.
- [x] D8.1 Run-profile contract and isolation. The authenticated API accepts up to four validated browser/viewport/device profiles, rejects incremental/profile combinations, and carries the exact matrix through durable jobs, run metadata, graph state, case expansion, execution, replay, events, and evidence. Cases use isolated contexts and stable profile-suffixed IDs. The generated plan snapshot remains profile-independent. A hard 400-case expansion limit prevents an oversized matrix. Full-profile UI editing and profile-aware incremental baselines are deferred, with incremental profile requests rejected safely.
- [x] D8.2 Vetted accessibility audit. An opt-in, pinned axe-core runner now audits a bounded set of discovered public routes, persists redacted typed results, emits rule-specific findings, and leaves incomplete audits inconclusive. Chromium clean/violation fixtures and privacy/budget contract tests pass. Execution preceded D8.1 because the accessibility path is single-profile and does not depend on matrix identity.
- [x] D8.3 Deterministic visual baseline comparison. Added an authenticated, operator-driven PNG baseline API with an immutable manifest keyed by full execution identity, opaque SHA-256 identity IDs, strict same-identity comparison, bounded PNG input/dimensions, deterministic per-pixel changed ratio/bounds, and retrievable/deletable diff artifacts. Corrupt, missing, dimension-drifted, or environment-drifted baselines return `INELIGIBLE`. `DIFF` never creates a Finding. The API does not yet capture screenshots from graph cases automatically. See the D8.3 API section in `HOW_TO_RUN.md`.
- [x] D8.4 Multimodal visual inspection. Added a disabled-by-default hosted VLM endpoint for explicitly supplied canvas/video/cross-origin PNG evidence, with a per-call/token/time bound, cost/token metadata when returned by the provider, untrusted-page prompt handling, profile/deployment identity digest, and a hypothesis-only result type. The existing model gateway validates structured output. Local SigLIP and local VLM weights were not added because no model asset/runtime has been selected. Ordinary runs do not invoke this endpoint.
- [x] D8.5 Bounded adaptive case augmentation. Added one post-normal-pass augmentation phase through the existing cheap model gateway. It receives only opaque IDs for captured, public same-origin routes plus failed action names, and can emit at most three `goto` + visible-text `assert` cases. Output routes are schema-enumerated from crawler state, actions are fixed/read-only, profiles are applied under the same total cap, and the existing gateway/run budgets, tester guard, oracles, evidence gate, and reporting are reused. Model errors skip augmentation without changing normal results. Test-plan cache snapshots remain unchanged.
- [x] D8.6 Role-aware authenticated workflows. Requests carry named roles and credential references only. Login and test contexts are isolated per role, browser storage state stays in memory, run artifacts do not persist storage-state JSON, graph snapshots scrub known credential values, and role-scoped screenshots and live replays are disabled. Role-scoped test IDs and outcomes remain distinct. A resumed tester can re-authenticate after restoring a checkpoint without saving session cookies. API/UI role setup is API-only, and optional test-data hooks are not included.
- [x] D8.7 Authorized race/fault campaigns. Requests explicitly authorize offline, 3G, and deterministic double-submit profiles. The double-submit profile requires a disposable-state attestation. The guard checks fixed action/value pairs and caps fault actions at 20 per run. Fault windows are capped at 30 seconds and case-context teardown restores browser state. Arbitrary request interception and production-target fault profiles remain unavailable.
- [x] D8.8 Evidence-labelled explanations and interface matrix. Accepted reports now carry a separate evidence-labelled `hypothesis`, confidence, supporting/contradicting references, and optional source location. Source locations require an exact registered deployment/revision match and a bounded relative-path mapping manifest. Ambiguous or stale mappings are omitted. The UI and Markdown reports label the explanation as a hypothesis. MCP remains local stdio as documented in the interface matrix.

#### D8.8 MCP interface slice

- Files: `packages/agent/src/oculus/mcp/server.py`, `packages/agent/src/oculus/mcp/__init__.py`, `packages/agent/src/oculus/cli.py`, `packages/agent/pyproject.toml`, `packages/agent/tests/test_mcp_server.py`, `.env.example`, `docs/HOW_TO_RUN.md`, `docs/interface-support.md`, and this plan/progress record.
- Tool/API contract: `oculus_health` uses `GET /health`; `list_applications` uses `GET /applications`; `list_deployments` uses `GET /applications/{application_id}/deployments`; `list_runs` uses `GET /runs`; `get_run` uses `GET /runs/{run_id}`; `get_run_reports` uses `GET /runs/{run_id}/reports`; `start_deployment_run` uses `POST /applications/{application_id}/deployments/{deployment_id}/runs`; `cancel_run` uses `POST /runs/{run_id}/cancel`. The HTTP client requires 2xx JSON, applies the existing bearer token, rejects redirects, and caps response bodies at 1 MB. MCP projections cap pagination and text and omit artifact file paths.
- Edge cases: absent or invalid token, unreachable API, timeout, non-HTTPS remote API URL, invalid IDs, excessive page size, oversized/invalid response JSON, unknown run/deployment, and queue state conflicts.
- Acceptance: tool discovery lists eight tools; mocked API contract tests verify each tool route and token; invalid input never reaches the API; response projection omits paths and caps text; a subprocess test performs stdio startup, protocol tool invocation, and clean shutdown. Remote HTTP and user-specific token scopes are explicitly outside this slice.

- [x] Added an MCP stdio server using the official Python SDK. It uses the existing API bearer token and bounded API responses. Run creation is limited to a registered deployment, identifiers and pagination are validated, report payloads are projected to a bounded safe field set, and API error bodies are not forwarded to the MCP caller.
- [x] Added the `oculus mcp serve` command, MCP host setup instructions, and the interface support matrix in `interface-support.md`.
- [x] MCP protocol tests cover tool discovery, API-token forwarding, registered-deployment run triggering, cancel/read tools, invalid arguments, sanitized auth errors, bounded output, and API URL validation.
- [ ] Streamable HTTP transport and per-user OAuth authorization are not part of this local MCP support slice.
