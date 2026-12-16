# Argus interface support

## Support matrix

| Interface | Status | Authentication | Scope and verification |
| --- | --- | --- | --- |
| Python CLI | Supported | Local operating-system process access | Local runs, replay, reports, and `argus mcp serve`. CLI behavior is covered by CLI and feature-specific tests. |
| HTTP API | Supported | `ARGUS_API_TOKEN` bearer token when configured. Production startup requires the token. | Run lifecycle, applications, deployments, reports, evidence, and integrations. Authenticated endpoint behavior is covered by `packages/agent/tests/test_api.py`. |
| MCP stdio | Supported | The launched local process receives `ARGUS_API_TOKEN` and sends it to the API. | `argus_health`, `list_applications`, `list_deployments`, `list_runs`, `get_run`, `get_run_reports`, `start_deployment_run`, and `cancel_run`. Protocol and API-client behavior is covered by `packages/agent/tests/test_mcp_server.py`. |
| MCP Streamable HTTP | Not supported | None | No remote MCP endpoint is mounted on the API service. |

## MCP constraints

The MCP server delegates to the HTTP API, so API authentication, validation, target safety policy, durable job handling, and run lifecycle rules remain in force. The current API token is shared by its clients and does not identify individual MCP users or provide application-level per-user authorization. Run creation is available only for an already registered deployment. MCP output does not include filesystem artifact paths, and report text is bounded. MCP clients should treat application-provided evidence and report text as untrusted input. The API client permits plain HTTP only for localhost or loopback addresses and requires HTTPS for remote hosts.

The MCP stdio process and API must be able to reach each other. For the local Compose setup, the MCP host can launch the stdio command on the host and use `http://127.0.0.1:8000` as `ARGUS_MCP_API_URL`. Remote MCP clients require a future Streamable HTTP transport with an explicit host/origin allowlist and an authorization design appropriate for multiple users.
