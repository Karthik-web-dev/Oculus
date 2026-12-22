# Remaining implementation and release work

This list separates code follow-ups from validation that requires external services, credentials, or datasets. The authoritative details remain in [`docs/implementation-progress.md`](../docs/implementation-progress.md) and the D8/release plans in `docs/`.

## Code and product follow-ups

- Add a raw Source Map v3 parser if generated-to-source VLQ mappings need to be supplied directly. Current source locations accept only a bounded, pre-resolved mapping manifest.
- Add role editing and credential-reference setup to the dashboard if API-only role configuration is insufficient. Add optional test-data seeding hooks only with a target-specific, bounded contract.
- Decide whether graph cases should automatically capture and compare visual baselines. Current baseline comparison is operator-driven.
- Decide whether local SigLIP/local VLM assets and automatic screenshot routing are needed. They are currently excluded, and hosted visual inspection is an explicit opt-in endpoint.
- Docker Compose isolates agent egress and routes browser and public HTTP traffic through a source-restricted proxy that validates DNS answers and pins outbound sockets to numeric IPs. The full Compose stack now runs with this topology, a fixed-upstream host ingress, and preserved named volumes. Actual Chromium requests verified public access, the internal demo target, and metadata denial. Standalone production deployments still need an equivalent network-enforced boundary.
- A recommended 24-hour backup cadence, 30-day retention, 24-hour RPO, four-hour RTO, monthly restore drill, encryption/off-site requirements, and artifact archive/restore-check tool are documented. File-based tests and a real named Docker volume round-trip passed. Operators still need to configure the chosen encrypted off-site destination and verify its lifecycle policy.

## Validation gates

- Run the full browser suite with the pinned Playwright Chromium, Firefox, and WebKit binaries available. The current Windows session lacks local Chromium, and Docker engine access was denied during the latest check.
- Full Compose runtime verification now passes: services are healthy, agent readiness reports PostgreSQL and artifact storage healthy, localhost UI/API/sample/temporal/database routes respond, and Chromium in the running agent can reach a public site and the internal demo while metadata destinations are denied. Re-run this smoke check after future deployment-network changes.
- Run live Slack, Jira, and Linear acceptance with sandbox credentials, including signed inbound callbacks and retry behavior. The local adapter/outbox suite passes, but no provider credentials or disposable destinations are configured, so mock tests do not establish live-provider acceptance.
- Run the controlled full-versus-incremental benchmark on the same deployment, then an independent held-out evaluation. Model credentials and an independent split were unavailable, so real detection, latency, token, and cost results remain unmeasured.
- Confirm a clean full-suite CI run for the latest commit before making a release-readiness claim. The latest MCP code has focused local checks, while hosted status for that exact revision was unavailable during this session.

## Deferred interfaces

Remote Streamable HTTP MCP and per-user OAuth are not part of the current local stdio MCP contract. They should be scoped separately if remote multi-user MCP access is required.
