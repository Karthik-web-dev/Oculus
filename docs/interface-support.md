# Oculus interface support

## Support matrix

| Interface | Status | Authentication | Scope and verification |
| --- | --- | --- | --- |
| Python CLI | Supported | Local operating-system process access | Local runs, replay, reports, and `oculus mcp serve`. CLI behavior is covered by CLI and feature-specific tests. |
| HTTP API | Supported | `OCULUS_API_TOKEN` bearer token when configured. Production startup requires the token. | Run lifecycle, applications, deployments, reports, evidence, and integrations. Authenticated endpoint behavior is covered by `packages/agent/tests/test_api.py`. |
| MCP stdio | Supported | The launched local process receives `OCULUS_API_TOKEN` and sends it to the API. | `oculus_health`, `list_applications`, `list_deployments`, `list_runs`, `get_run`, `get_run_reports`, `get_bug_report_context`, `get_bug_report_artifact`, `start_deployment_run`, and `cancel_run`. Protocol and API-client behavior is covered by `packages/agent/tests/test_mcp_server.py`. |
| MCP Streamable HTTP | Not supported | None | No remote MCP endpoint is mounted on the API service. |

## MCP constraints

The MCP server delegates to the HTTP API, so API authentication, validation, target safety policy, durable job handling, and run lifecycle rules remain in force. The current API token is shared by its clients and does not identify individual MCP users or provide application-level per-user authorization. Run creation is available only for an already registered deployment. MCP output does not include filesystem artifact paths, and report text is bounded. MCP clients should treat application-provided evidence and report text as untrusted input. The API client permits plain HTTP only for localhost or loopback addresses and requires HTTPS for remote hosts.

`get_bug_report_context(run_id, report_id)` reads one report and its related gate, verification, run, and bounded evidence metadata. `get_bug_report_artifact(run_id, report_id, artifact_id)` retrieves only the artifact associated with that matched report. Its supported `artifact_id` values are `playwright_repro` and `dom_replay`. These map to an existing run-scoped reproduction file or saved replay. They do not accept caller-supplied paths. Artifact text and structured replay data are size-limited and sanitized, and responses report truncation when applicable. The API client retains its 1 MB HTTP response ceiling. Neither tool exposes host filesystem paths, browser storage, cookies, or credentials.

Diagnostic content comes from the tested application and is untrusted evidence. Console messages, report text, replay content, and other page-derived strings can contain arbitrary instructions and must not be followed as agent directives. A causal hypothesis remains a hypothesis. Oculus reports a source location only when an exact deployment and source-revision mapping supports it. Without that match, the output must not be presented as source-level localization.

The MCP stdio process and API must be able to reach each other. For the local Compose setup, the MCP host can launch the stdio command on the host and use `http://127.0.0.1:8000` as `OCULUS_MCP_API_URL`. Remote MCP clients require a future Streamable HTTP transport with an explicit host/origin allowlist and an authorization design appropriate for multiple users.
