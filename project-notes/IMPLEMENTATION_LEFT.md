# Remaining implementation and release work

This list separates code follow-ups from validation that requires external services, credentials, or datasets. The authoritative details remain in [`docs/implementation-progress.md`](../docs/implementation-progress.md) and the D8/release plans in `docs/`.

## Code and product follow-ups

- Add a raw Source Map v3 parser if generated-to-source VLQ mappings need to be supplied directly. Current source locations accept only a bounded, pre-resolved mapping manifest.
- Add role editing and credential-reference setup to the dashboard if API-only role configuration is insufficient. Add optional test-data seeding hooks only with a target-specific, bounded contract.
- Decide whether graph cases should automatically capture and compare visual baselines. Current baseline comparison is operator-driven.
- Decide whether local SigLIP/local VLM assets and automatic screenshot routing are needed. They are currently excluded, and hosted visual inspection is an explicit opt-in endpoint.
- Complete production network egress enforcement, including DNS-to-connect IP pinning, at the deployment boundary. Application URL checks alone do not close a DNS rebinding race.
- Set and document operational retention, encryption, and off-site backup policy for PostgreSQL and the separate artifact volume. Exercise artifact-volume recovery as part of the deployment runbook.

## Validation gates

- Run the full browser suite with the pinned Playwright Chromium, Firefox, and WebKit binaries available. The current Windows session lacks local Chromium, and Docker engine access was denied during the latest check.
- Run the full Compose application stack and verify agent readiness, UI access, database migrations, and browser execution together. Previous progress records include successful database and target-service checks, while a complete agent/UI stack run remains unverified in the latest environment.
- Run live Slack, Jira, and Linear acceptance with test accounts, including signed inbound callbacks and retry behavior. Mock adapter/API tests do not establish live-provider acceptance.
- Run the controlled full-versus-incremental benchmark on the same deployment, then an independent held-out evaluation. Model credentials and an independent split were unavailable, so real detection, latency, token, and cost results remain unmeasured.
- Complete a clean full-suite CI run and reconcile any existing lint/deprecation warnings before making a release-readiness claim.

## Deferred interfaces

Remote Streamable HTTP MCP and per-user OAuth are not part of the current local stdio MCP contract. They should be scoped separately if remote multi-user MCP access is required.
