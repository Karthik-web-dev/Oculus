from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest
from argus.mcp.server import ArgusMcpApi, create_mcp_server
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client


async def _call_tool(server, name: str, arguments: dict | None = None):
    async with Client(server, raise_exceptions=True) as client:
        return await client.call_tool(name, arguments or {})


@pytest.mark.asyncio
async def test_mcp_protocol_lists_expected_argus_tools_and_reads_applications():
    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/applications"
        assert request.headers["authorization"] == "Bearer test-token"
        assert request.url.params["limit"] == "5"
        return httpx.Response(200, json={
            "items": [{"id": "app-1", "name": "Shop", "url": "https://shop.test",
                       "environment": "staging", "revision": 4, "spec": "internal spec"}],
            "total": 1,
        })

    server = create_mcp_server(
        "https://argus.test", "test-token", transport=httpx.MockTransport(handle),
    )
    async with Client(server, raise_exceptions=True) as client:
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "argus_health", "list_applications", "list_deployments", "list_runs",
            "get_run", "get_run_reports", "start_deployment_run", "cancel_run",
        }
        result = await client.call_tool("list_applications", {"limit": 5})

    assert result.is_error is False
    assert result.structured_content == {
        "items": [{"id": "app-1", "name": "Shop", "url": "https://shop.test",
                   "environment": "staging", "revision": 4}],
        "total": 1, "limit": 5, "offset": 0,
    }


@pytest.mark.asyncio
async def test_start_run_uses_only_registered_deployment_endpoint():
    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/applications/app-1/deployments/deploy-1/runs"
        assert request.headers["authorization"] == "Bearer token"
        assert request.content == b""
        return httpx.Response(202, json={"run_id": "run-1", "status": "queued"})

    server = create_mcp_server("https://argus.test", "token", transport=httpx.MockTransport(handle))
    result = await _call_tool(server, "start_deployment_run", {
        "application_id": "app-1", "deployment_id": "deploy-1",
    })
    assert result.is_error is False
    assert result.structured_content == {"run_id": "run-1", "status": "queued"}


@pytest.mark.asyncio
async def test_deployment_run_listing_and_cancellation_use_fixed_api_routes():
    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer token"
        if request.url.path == "/applications/app-1/deployments":
            assert request.method == "GET"
            return httpx.Response(200, json={"items": [{
                "id": "deployment-1", "deployment_key": "staging-42", "environment": "staging",
                "target_url": "https://shop.test", "source_revision": "abc123",
            }]})
        if request.url.path == "/runs":
            assert request.method == "GET"
            assert request.url.params["application_id"] == "app-1"
            return httpx.Response(200, json={"items": [{
                "run_id": "run-1", "status": "running", "target_url": "https://shop.test",
            }], "total": 1})
        if request.url.path == "/runs/run-1/cancel":
            assert request.method == "POST"
            return httpx.Response(202, json={"run_id": "run-1", "status": "cancelling"})
        raise AssertionError(f"unexpected Argus API request {request.url}")

    server = create_mcp_server("https://argus.test", "token", transport=httpx.MockTransport(handle))
    async with Client(server, raise_exceptions=True) as client:
        deployments = await client.call_tool("list_deployments", {"application_id": "app-1"})
        runs = await client.call_tool("list_runs", {"application_id": "app-1"})
        cancelled = await client.call_tool("cancel_run", {"run_id": "run-1"})
    assert deployments.is_error is False
    assert deployments.structured_content["items"][0]["deployment_key"] == "staging-42"
    assert runs.is_error is False
    assert runs.structured_content["items"][0]["run_id"] == "run-1"
    assert cancelled.is_error is False
    assert cancelled.structured_content["status"] == "cancelling"


@pytest.mark.asyncio
async def test_mcp_tools_reject_invalid_ids_and_limits_before_api_call():
    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected Argus API request {request.url}")

    server = create_mcp_server("https://argus.test", transport=httpx.MockTransport(fail_if_called))
    invalid_id = await _call_tool(server, "get_run", {"run_id": "../private"})
    excessive_limit = await _call_tool(server, "list_runs", {"limit": 500})
    assert invalid_id.is_error is True
    assert "run_id" in invalid_id.content[0].text
    assert excessive_limit.is_error is True
    assert "1–50" in excessive_limit.content[0].text


@pytest.mark.asyncio
async def test_mcp_tool_reports_auth_error_without_echoing_server_body():
    async def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "secret server diagnostic"})

    server = create_mcp_server("https://argus.test", "bad-token", transport=httpx.MockTransport(handle))
    result = await _call_tool(server, "get_run", {"run_id": "run-1"})
    assert result.is_error is True
    assert "authentication failed" in result.content[0].text
    assert "secret server diagnostic" not in result.content[0].text


@pytest.mark.asyncio
async def test_mcp_report_and_run_results_omit_paths_and_bound_text():
    async def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/runs/run-1":
            return httpx.Response(200, json={
                "run_id": "run-1", "status": "completed", "target_url": "https://shop.test",
                "artifacts": [{"path": "C:/private/file"}], "summary": {
                    "artifact_dir": "C:/private/run", "findings": [{"id": "f1"}],
                    "test_results": [{"id": "t1"}], "metrics": {"tests_run": 1, "private": "omit"},
                },
            })
        return httpx.Response(200, json={"reports": [{
            "id": "bug-1", "severity": "P1", "title": "Issue", "expected": "e" * 5000,
            "actual": "actual", "playwright_repro_path": "C:/private/repro", "evidence": {"path": "C:/private"},
        }]})

    server = create_mcp_server("https://argus.test", transport=httpx.MockTransport(handle))
    run_result = await _call_tool(server, "get_run", {"run_id": "run-1"})
    report_result = await _call_tool(server, "get_run_reports", {"run_id": "run-1"})
    run_data = run_result.structured_content
    report_data = report_result.structured_content
    serialized = json.dumps([run_data, report_data])
    assert run_result.is_error is False and report_result.is_error is False
    assert "C:/private" not in serialized
    assert "private" not in serialized
    assert len(report_data["reports"][0]["expected"]) == 1200


@pytest.mark.asyncio
async def test_api_client_rejects_credentials_in_configured_url():
    with pytest.raises(ValueError, match="credentials"):
        ArgusMcpApi("https://user:password@argus.test")
    with pytest.raises(ValueError, match="HTTPS"):
        ArgusMcpApi("http://argus.example.com")


@pytest.mark.asyncio
async def test_stdio_process_performs_real_handshake_tool_call_and_shutdown():
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"status":"ok","service":"argus-agent"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    api_server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    api_thread = Thread(target=api_server.serve_forever, daemon=True)
    api_thread.start()
    host = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from argus.mcp.server import run_stdio; run_stdio()"],
        env={
            "ARGUS_MCP_API_URL": f"http://127.0.0.1:{api_server.server_port}",
            "ARGUS_SKIP_DOTENV": "1",
        },
    )
    try:
        async with Client(stdio_client(host), read_timeout_seconds=10) as client:
            result = await client.call_tool("argus_health", {})
        assert result.is_error is False
        assert result.structured_content == {"status": "ok", "service": "argus-agent"}
    finally:
        api_server.shutdown()
        api_server.server_close()
        api_thread.join(timeout=2)
