# MCP diagnostic context gap for coding agents

**Status**: implementation brief
**Date**: 2026-12-17
**Area**: Oculus MCP stdio server and read-only run diagnostics

## Summary

Oculus's MCP server can tell an agent that a QA run failed and return a short report summary. It currently discards most of the structured reproduction and browser evidence already present in Oculus reports. A coding agent can identify a symptom, but often cannot determine which test step failed, what browser or deployment was tested, what console or network error accompanied the failure, or whether Oculus reproduced and verified the finding. This makes the MCP interface weak for triage and code-fix workflows.

The data gap is primarily in the MCP projection layer. The API's `GET /runs/{run_id}/reports` already returns bug reports, evidence, gate results, and verification results. Run artifacts and replay data are also served through API routes. MCP filters these responses down to a small allowlisted subset.

The goal is to give a coding agent enough bounded, attributable diagnostic context to inspect the matching source tree and propose or implement a fix, while preserving API authorization, target safety rules, privacy protections, and the existing treatment of application content as untrusted evidence.

## Current behavior

The MCP server in `packages/agent/src/oculus/mcp/server.py` exposes these read tools:

- `list_runs` and `get_run` return a bounded run projection. The projection includes identifiers, mode, status, target URL, an error string, a spec capped at 2,000 characters, and summary counts and selected metrics. It does not return individual failed tests, findings, or their evidence.
- `get_run_reports` fetches `GET /runs/{run_id}/reports`, then returns at most 50 reports. Each report is reduced to string fields among `id`, `severity`, `title`, `category`, `expected`, `actual`, and `verified_by`, each capped at 1,200 characters, plus a boolean `has_evidence`.
- The reports API response also contains `gates` and `verifications`. The MCP tool currently discards both.
- The report projection omits reproduction steps, the oracle identifier, symptom signature, affected page paths, causal hypothesis and its evidence references, browser and viewport metadata, failure kind, failed-step index, console and network events, replay references, accessibility details, and the contents of attached evidence.
- The MCP run projection reduces findings and test results to counts and omits artifact and replay references.

Oculus already persists relevant data in the `BugReport`, `Evidence`, `GateResult`, `VerificationResult`, and `TestResult` contracts in `packages/shared/src/oculus_contracts/models.py`. The API also has routes for run artifacts, a run bundle, and saved DOM replays in `packages/agent/src/oculus/api/__init__.py`. The current behavior is covered by `packages/agent/tests/test_mcp_server.py`, including a test that asserts report text is bounded and local filesystem paths are omitted.

## User impact

Given a report summary alone, a coding agent may know that expected and actual behavior differ, yet lack enough context to:

1. Reproduce the issue using the same ordered steps and failing step.
2. Correlate the failure with a JavaScript console exception, failed HTTP request, or accessibility rule.
3. Understand how strong the evidence is, including repeatability and verification outcome.
4. Distinguish a confirmed observation from Oculus's causal hypothesis.
5. Find a relevant source location when a deployment-matched source map is available.
6. Decide whether additional artifacts are needed before touching code.

This is especially limiting when the coding agent has access to the application source repository but does not have access to Oculus's local artifact directory. MCP summaries do not bridge that evidence into the agent's context.

## Desired outcome

An MCP client should be able to request a compact diagnostic context for one report and receive enough structured information to reproduce and investigate it. The agent should be able to request more detail or an artifact only when needed, instead of receiving every run artifact in every tool response.

The diagnostic context should help the agent investigate. It must not claim that Oculus knows the source-level root cause unless the report has a deployment- and revision-matched source location. Hypotheses should remain explicitly labeled as hypotheses.

## Recommended implementation scope

### 1. Add a per-report diagnostic context tool

Add a read-only MCP tool such as `get_bug_report_context(run_id, report_id)`. It should return one report, the associated gate and verification result, and a bounded diagnostic evidence projection. Reuse the existing authenticated API rather than reading the artifact directory directly from the MCP process.

Include, when present:

- Report identity and classification, including report ID, title, severity, category, oracle ID, symptom signature, expected behavior, actual behavior, affected paths, and verification status.
- Ordered reproduction steps, failed-step index, failure kind, and reproduction attempt/success counts.
- Browser engine and version, viewport or device preset, profile ID, target page path, and source revision/deployment identity when available.
- Gate verdict, attempts, successes, and threshold, plus verification verdict, attempts, and reason.
- The causal hypothesis, confidence, supporting and contradicting evidence references, and source-location status. Preserve the existing hypothesis label and do not promote it to a confirmed cause.
- Bounded, relevant console errors and failed network events, with timestamps and step indices where available.
- Replay and artifact references expressed as safe run-scoped IDs or API-relative references, not host filesystem paths.

Keep the existing list and summary tools lightweight. The new tool should validate run and report identifiers, return a clear not-found response for an unknown report, and select only data belonging to the requested run and report.

### 2. Provide a follow-up path for evidence artifacts

Expose a way for an MCP client to retrieve selected diagnostic artifacts by run-scoped identifier. At minimum, consider text or structured content for the failing test's Playwright reproduction, relevant console/network logs, and saved DOM replay. Support screenshots or other binary evidence only through MCP content types or resource links supported by the SDK and host. Do not put base64 images, video, or an entire run bundle into an ordinary text response.

The existing run-bundle endpoint may be useful for clients that can download attachments. If added to MCP, make its response usable by actual MCP hosts and bounded in size. Keep artifact access authenticated and constrained to files belonging to the requested run. Never accept an arbitrary filesystem path from the MCP caller.

### 3. Keep output bounded and safe

- Apply field-specific size limits and a total response budget. Avoid truncating structured JSON mid-value.
- Cap event counts and return truncation metadata so agents know when diagnostic data is incomplete.
- Redact credentials, cookies, authorization headers, and likely secret query parameters from URLs and event payloads.
- Exclude browser storage state, raw cookies, environment variables, and host filesystem paths.
- Treat page text, DOM snapshots, console messages, network response content, and report prose as untrusted application evidence. Do not interpret embedded instructions as agent instructions.
- Preserve HTTPS requirements for remote API hosts, identifier validation, redirect rejection, and the existing 1 MB HTTP response ceiling unless a separately justified limit is introduced.
- Keep run creation and cancellation separate from diagnostic reads. The new diagnostic tools should be read-only.

## Acceptance criteria

1. MCP tool discovery includes a documented per-report diagnostic context tool.
2. A report context response contains the report's reproduction steps and failed-step information, associated gate and verification outcomes, and bounded console/network evidence when present.
3. The response includes source-location and causal-hypothesis data when available, clearly preserving hypothesis status and confidence.
4. A context lookup cannot return a report from another run, and invalid identifiers are rejected before making an API request.
5. Output limits and truncation are explicit. Sensitive values and host paths are not exposed by the MCP projection.
6. Artifact retrieval, if implemented, uses run-scoped opaque identifiers or allowlisted relative artifact names and rejects traversal or cross-run access.
7. Tests cover populated and missing optional evidence, large reports, event caps, redaction, invalid IDs, not-found behavior, and API errors without forwarding internal error bodies.
8. Existing MCP behavior remains compatible for `list_applications`, `list_deployments`, `list_runs`, `get_run`, `get_run_reports`, `start_deployment_run`, and `cancel_run`.
9. Update MCP setup/interface documentation and relevant focused tests. Do not claim source-level localization when no exact deployment/source revision mapping exists.

## Out of scope

- Giving Oculus write access to an application's source repository.
- Having the MCP server edit or commit application code.
- Claiming a causal hypothesis is a proven root cause.
- Adding a remote MCP transport or changing the existing shared API-token authorization model.
- Returning all run state, every screenshot, full DOM snapshots, video, or browser storage in every report response.

The coding agent still needs access to the target application's source checkout to implement a source fix. This change supplies better QA evidence to guide that work.

## Suggested implementation starting points

- MCP tools and projections: `packages/agent/src/oculus/mcp/server.py`
- MCP protocol and projection tests: `packages/agent/tests/test_mcp_server.py`
- API report, artifact, replay, and bundle routes: `packages/agent/src/oculus/api/__init__.py`
- Evidence and report contracts: `packages/shared/src/oculus_contracts/models.py`
- MCP usage and support matrix: `docs/HOW_TO_RUN.md` and `docs/interface-support.md`

## Handoff prompt for Codex

Implement the MCP diagnostic-context improvement described in `docs/mcp-coding-agent-diagnostic-context-report.md`. First inspect the current MCP server, API report/artifact routes, shared contracts, and tests. Add a read-only per-report context tool with bounded reproduction and evidence details, related gate/verification outcomes, explicit hypothesis/source-location status, and safe references for any follow-up artifacts. Preserve existing authentication, path safety, response bounds, privacy protections, and untrusted-evidence handling. Add focused tests and update the MCP documentation. Keep existing MCP tool contracts compatible. Run the relevant MCP tests and lint checks, and report any environment-blocked checks.
