from __future__ import annotations

import gzip
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import httpx
import pytest
from oculus import api as oculus_api
from oculus.api import RunService
from oculus.mcp.server import OculusMcpApi, _safe_replay, create_mcp_server
from oculus.vision.baselines import VisualBaselineStore
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client


async def _call_tool(server, name: str, arguments: dict | None = None):
    async with Client(server, raise_exceptions=True) as client:
        return await client.call_tool(name, arguments or {})


@pytest.mark.asyncio
async def test_mcp_protocol_lists_expected_oculus_tools_and_reads_applications():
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
        "https://oculus.test", "test-token", transport=httpx.MockTransport(handle),
    )
    async with Client(server, raise_exceptions=True) as client:
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "oculus_health", "list_applications", "list_deployments", "list_runs",
            "get_run", "get_run_reports", "get_bug_report_context", "get_bug_report_artifact",
            "start_deployment_run", "cancel_run",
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

    server = create_mcp_server("https://oculus.test", "token", transport=httpx.MockTransport(handle))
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
        raise AssertionError(f"unexpected Oculus API request {request.url}")

    server = create_mcp_server("https://oculus.test", "token", transport=httpx.MockTransport(handle))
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
        raise AssertionError(f"unexpected Oculus API request {request.url}")

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(fail_if_called))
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

    server = create_mcp_server("https://oculus.test", "bad-token", transport=httpx.MockTransport(handle))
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

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(handle))
    run_result = await _call_tool(server, "get_run", {"run_id": "run-1"})
    report_result = await _call_tool(server, "get_run_reports", {"run_id": "run-1"})
    run_data = run_result.structured_content
    report_data = report_result.structured_content
    serialized = json.dumps([run_data, report_data])
    assert run_result.is_error is False and report_result.is_error is False
    assert "C:/private" not in serialized
    assert "private" not in serialized
    assert len(report_data["reports"][0]["expected"]) == 1200


def _diagnostic_report(report_id: str, finding_id: str, *, evidence: dict | None = None) -> dict:
    return {
        "id": report_id,
        "severity": "P1",
        "title": f"Issue {report_id}",
        "category": "functional",
        "oracle_id": "oracle-checkout",
        "symptom_signature": "checkout-total-mismatch",
        "expected": "Total should be 12.00",
        "actual": "Total was 10.00",
        "steps": [
            {"action": "click", "locator": "button[name=Checkout]"},
            {"action": "fill", "locator": "input[name=password]", "value": "sample-password-secret"},
        ],
        "affected_paths": ["/checkout"],
        "verified_by": "red_team",
        "evidence": evidence if evidence is not None else {
            "finding_id": finding_id,
            "steps": [{"action": "click", "locator": "button[name=Checkout]"}],
            "failure_kind": "assertion",
            "failed_step_index": 0,
            "reproduction": {"attempts": 3, "successes": 2, "contexts": ["clean-browser"]},
            "browser_engine": "chromium",
            "browser_version": "130.0",
            "viewport": {"width": 1280, "height": 720},
            "profile_id": "desktop-chrome",
            "console": [{"level": "error", "message": "checkout.js failed", "timestamp": "2026-12-17T12:00:00Z", "step_index": 0}],
            "network": [{"url": "https://shop.test/api/cart", "method": "POST", "status": 500, "failed": True,
                         "timestamp": "2026-12-17T12:00:01Z", "step_index": 0, "failure": "HTTP 500"}],
            "replay": {"path": "replays/report-f1.json.gz", "step_offsets_ms": {"0": 120}, "truncated": False},
        },
        "replay_ref": {"path": "replays/report-f1.json.gz", "offset_ms": 80},
        "causal_hypothesis": {
            "status": "hypothesis",
            "explanation": "The cart total may be calculated from stale state.",
            "confidence": 0.72,
            "supporting_evidence": ["evidence-cart"],
            "contradicting_evidence": ["evidence-cache"],
            "source_location": {"file": "src/cart.ts", "line": 42, "column": 3},
            "source_location_status": "matched",
        },
    }


@pytest.mark.asyncio
async def test_bug_report_context_includes_bounded_evidence_and_only_matching_gate_and_verification():
    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer token"
        if request.url.path == "/runs/run-1":
            return httpx.Response(200, json={"run_id": "run-1", "target_url": "https://shop.test/checkout",
                                             "deployment_id": "deploy-1", "source_revision": "abc123"})
        assert request.url.path == "/runs/run-1/reports"
        return httpx.Response(200, json={
            "reports": [
                _diagnostic_report("report-f1", "f1"),
                _diagnostic_report("report-f2", "f2", evidence={"finding_id": "f2"}),
            ],
            "gates": [
                {"finding_id": "f1", "verdict": "ACCEPTED", "attempts": 3, "successes": 2,
                 "threshold": 0.66, "evidence_refs": ["evidence-cart"]},
                {"finding_id": "f2", "verdict": "REJECTED", "attempts": 3, "successes": 0,
                 "threshold": 0.66, "evidence_refs": ["evidence-other"]},
            ],
            "verifications": [
                {"finding_id": "f1", "verdict": "CONFIRMED", "attempts": 2, "reason": "Independent replay matched.",
                 "evidence_refs": ["evidence-cart"]},
                {"finding_id": "f2", "verdict": "REFUTED", "attempts": 1, "reason": "Did not reproduce.",
                 "evidence_refs": ["evidence-other"]},
            ],
        })

    server = create_mcp_server("https://oculus.test", "token", transport=httpx.MockTransport(handle))
    result = await _call_tool(server, "get_bug_report_context", {"run_id": "run-1", "report_id": "report-f1"})
    assert result.is_error is False
    context = result.structured_content
    assert context["run_id"] == "run-1"
    assert context["id"] == "report-f1"
    assert context["oracle_id"] == "oracle-checkout"
    assert context["symptom_signature"] == "checkout-total-mismatch"
    assert context["reproduction"]["steps"][0]["action"] == "click"
    assert context["reproduction"]["steps"][1]["value"] == "[REDACTED]"
    assert context["reproduction"]["failed_step_index"] == 0
    assert context["reproduction"]["failure_kind"] == "assertion"
    assert context["reproduction"]["attempts"] == 3
    assert context["browser"]["engine"] == "chromium"
    assert context["browser"]["viewport"] == {"width": 1280, "height": 720}
    assert context["hypothesis"]["status"] == "hypothesis"
    assert context["hypothesis"]["confidence"] == 0.72
    assert context["hypothesis"]["source_location_status"] == "matched"
    assert context["gate"]["finding_id"] == "f1"
    assert context["gate"]["verdict"] == "ACCEPTED"
    assert context["verification"]["finding_id"] == "f1"
    assert context["verification"]["verdict"] == "CONFIRMED"
    assert context["console_events"]["items"][0]["step_index"] == 0
    assert context["console_events"]["returned"] == 1
    assert context["network_events"]["items"][0]["status"] == 500
    assert context["network_events"]["returned"] == 1
    assert context["replay"]["api_path"] == "/runs/run-1/replays/report-f1.json.gz"
    assert context["replay"]["offset_ms"] == 80
    serialized = json.dumps(context)
    assert "C:/" not in serialized and "C:\\\\" not in serialized
    assert "path" not in context["browser"]


@pytest.mark.asyncio
async def test_bug_report_context_handles_missing_optional_evidence_and_unknown_report():
    calls = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.path == "/runs/run-1/reports"
        report = _diagnostic_report("report-empty", "f-empty", evidence={"finding_id": "f-empty"})
        report.pop("steps")
        report.pop("causal_hypothesis")
        return httpx.Response(200, json={"reports": [report],
                                         "gates": [], "verifications": []})

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(handle))
    found = await _call_tool(server, "get_bug_report_context", {"run_id": "run-1", "report_id": "report-empty"})
    missing = await _call_tool(server, "get_bug_report_context", {"run_id": "run-1", "report_id": "does-not-exist"})
    assert found.is_error is False
    context = found.structured_content
    assert context["reproduction"]["steps"] == []
    assert context["reproduction"]["failed_step_index"] is None
    assert context["browser"]["engine"] is None
    assert context["hypothesis"] is None
    assert context["gate"] is None and context["verification"] is None
    assert context["console_events"]["items"] == []
    assert context["network_events"]["items"] == []
    assert missing.is_error is True
    assert "not found" in missing.content[0].text.lower()
    assert calls == 2


@pytest.mark.asyncio
async def test_bug_report_context_rejects_invalid_identifiers_before_api_call():
    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected Oculus API request {request.url}")

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(fail_if_called))
    invalid_run = await _call_tool(server, "get_bug_report_context", {"run_id": "../run", "report_id": "report-1"})
    invalid_report = await _call_tool(server, "get_bug_report_context", {"run_id": "run-1", "report_id": "../report"})
    assert invalid_run.is_error is True and "run_id" in invalid_run.content[0].text
    assert invalid_report.is_error is True and "report_id" in invalid_report.content[0].text


@pytest.mark.asyncio
async def test_bug_report_context_caps_and_redacts_untrusted_event_data():
    network = [{"url": f"https://shop.test/api/cart?token=secret-{index}", "method": "POST", "status": 500,
                "failed": True, "request_body": f"Authorization: Bearer secret-{index}",
                "response_headers": {"set-cookie": "session=secret-cookie"}, "step_index": index}
               for index in range(50)]
    report = _diagnostic_report("report-f1", "f1")
    report["playwright_repro_path"] = "C:/host/private/repro.spec.ts"
    report["evidence"]["trace_path"] = "C:/host/private/trace.zip"
    report["evidence"]["network"] = network
    report["evidence"]["console"] = [
        {"level": "error", "message": "Authorization: Bearer console-secret", "step_index": 0},
        *[{"level": "error", "message": "x" * 500, "step_index": 0} for _ in range(49)],
    ]

    async def handle(_request: httpx.Request) -> httpx.Response:
        if _request.url.path == "/runs/run-1":
            return httpx.Response(200, json={"run_id": "run-1", "target_url": "https://shop.test"})
        return httpx.Response(200, json={"reports": [report], "gates": [], "verifications": []})

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(handle))
    result = await _call_tool(server, "get_bug_report_context", {"run_id": "run-1", "report_id": "report-f1"})
    assert result.is_error is False
    context = result.structured_content
    assert context["console_events"]["truncated"] is True
    assert context["network_events"]["truncated"] is True
    assert context["console_events"]["returned"] < context["console_events"]["total"]
    assert context["network_events"]["returned"] < context["network_events"]["total"]
    assert len(json.dumps(context)) <= context["limits"]["max_response_bytes"]
    encoded = json.dumps(context).lower()
    assert "secret-" not in encoded
    assert "secret-cookie" not in encoded
    assert "console-secret" not in encoded
    assert "c:/host/private" not in encoded
    assert "trace.zip" not in encoded
    assert "repro.spec.ts" not in encoded


@pytest.mark.asyncio
async def test_bug_report_artifact_derives_run_scoped_urls_from_matched_report_and_bounds_content():
    seen: list[str] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/runs/run-1/reports":
            return httpx.Response(200, json={"reports": [
                {
                    "id": "report-f1",
                    "playwright_repro_path": "tests/repro/checkout.spec.ts",
                    "replay_ref": {"path": "replays/checkout.json.gz", "offset_ms": 100},
                    "evidence": {"replay": {"path": "replays/checkout.json.gz"}},
                },
                {
                    "id": "report-f2",
                    "playwright_repro_path": "tests/repro/other.spec.ts",
                    "replay_ref": {"path": "replays/other.json.gz", "offset_ms": 1},
                    "evidence": {"replay": {"path": "replays/other.json.gz"}},
                },
                {
                    "id": "report-absolute",
                    "playwright_repro_path": "C:/host/secrets/absolute.spec.ts",
                    "evidence": {},
                },
            ]})
        if request.url.path == "/runs/run-1/artifacts/tests/repro/checkout.spec.ts":
            return httpx.Response(
                200,
                text="test('repro');\n" + "x" * 70_000,
                headers={"content-type": "video/vnd.dlna.mpeg-tts"},
            )
        if request.url.path == "/runs/run-1/replays/checkout.json.gz":
            return httpx.Response(200, json={"events": [{"type": "click", "path": "/checkout"}], "private_path": "C:/host"})
        raise AssertionError(f"unexpected request URL {request.url}")

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(handle))
    repro = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-1", "report_id": "report-f1", "artifact_id": "playwright_repro",
    })
    replay = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-1", "report_id": "report-f1", "artifact_id": "dom_replay",
    })
    assert repro.is_error is False
    assert repro.structured_content["artifact_id"] == "playwright_repro"
    assert repro.structured_content["truncated"] is True
    assert len(repro.structured_content["content"].encode("utf-8")) <= 64_000
    assert "checkout.spec.ts" not in json.dumps(repro.structured_content)
    assert "C:/host" not in json.dumps(repro.structured_content)
    assert replay.is_error is False
    assert replay.structured_content["artifact_id"] == "dom_replay"
    assert "C:/host" not in json.dumps(replay.structured_content)
    assert "/runs/run-1/artifacts/tests/repro/checkout.spec.ts" in seen
    assert "/runs/run-1/replays/checkout.json.gz" in seen
    assert "/runs/run-1/artifacts/tests/repro/other.spec.ts" not in seen
    assert "/runs/run-1/replays/other.json.gz" not in seen
    absolute = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-1", "report_id": "report-absolute", "artifact_id": "playwright_repro",
    })
    assert absolute.is_error is True
    assert "/runs/run-1/artifacts/C:/host/secrets/absolute.spec.ts" not in seen


@pytest.mark.asyncio
async def test_bug_report_artifact_rejects_invalid_id_before_api_and_handles_report_absence():
    calls = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.url.path == "/runs/run-1/reports":
            return httpx.Response(200, json={"reports": []})
        raise AssertionError(f"artifact lookup should not be reached: {request.url}")

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(handle))
    invalid = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-1", "report_id": "report-1", "artifact_id": "../../etc/passwd",
    })
    assert invalid.is_error is True
    assert calls == 0
    missing = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-1", "report_id": "missing", "artifact_id": "playwright_repro",
    })
    assert missing.is_error is True
    assert "not found" in missing.content[0].text.lower()
    assert calls == 1


@pytest.mark.asyncio
async def test_mcp_diagnostic_tools_work_through_authenticated_fastapi_routes(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_DATABASE_URL", raising=False)
    monkeypatch.setenv("OCULUS_API_TOKEN", "mcp-e2e-token")
    monkeypatch.setattr(oculus_api, "settings", SimpleNamespace(
        artifact_dir=tmp_path,
        allowed_domains=(),
        allow_private_targets=True,
        api_token="mcp-e2e-token",
        deployment_mode="development",
    ))
    monkeypatch.setattr(oculus_api, "run_service", RunService(tmp_path))
    monkeypatch.setattr(oculus_api, "visual_baselines", VisualBaselineStore(tmp_path))
    store = oculus_api.run_service.store
    store.create("run-mcp-e2e", "https://shop.example", "Verify checkout totals")

    run_dir = store.runs_root / "run-mcp-e2e"
    reports_dir = run_dir / "reports"
    reports_dir.mkdir(parents=True)
    report = _diagnostic_report("report-f1", "f1")
    report["playwright_repro_path"] = "tests/repro/checkout.spec.ts"
    report["evidence"]["replay"] = {
        "path": "replays/checkout.json.gz", "step_offsets_ms": {"0": 120}, "truncated": False,
    }
    report["replay_ref"] = {"path": "replays/checkout.json.gz", "offset_ms": 100}
    (reports_dir / "bug_reports.json").write_text(json.dumps([report]), encoding="utf-8")
    (reports_dir / "gate_results.json").write_text(json.dumps([{
        "finding_id": "f1", "verdict": "ACCEPTED", "attempts": 3,
        "successes": 2, "threshold": 0.66, "evidence_refs": ["evidence-cart"],
    }]), encoding="utf-8")
    (reports_dir / "verification_results.json").write_text(json.dumps([{
        "finding_id": "f1", "verdict": "CONFIRMED", "attempts": 2,
        "reason": "Independent replay reproduced the checkout mismatch.",
        "evidence_refs": ["evidence-cart"],
    }]), encoding="utf-8")
    repro_path = run_dir / "tests" / "repro" / "checkout.spec.ts"
    repro_path.parent.mkdir(parents=True)
    repro_path.write_text("test('checkout total mismatch');", encoding="utf-8")
    replay_path = run_dir / "replays" / "checkout.json.gz"
    replay_path.parent.mkdir(parents=True)
    replay_path.write_bytes(gzip.compress(json.dumps({"events": [{"type": "click", "x": 4}]}).encode("utf-8")))

    server = create_mcp_server(
        "http://127.0.0.1:8000",
        "mcp-e2e-token",
        transport=httpx.ASGITransport(app=oculus_api.app),
    )
    context = await _call_tool(server, "get_bug_report_context", {
        "run_id": "run-mcp-e2e", "report_id": "report-f1",
    })
    repro = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-mcp-e2e", "report_id": "report-f1", "artifact_id": "playwright_repro",
    })
    replay = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-mcp-e2e", "report_id": "report-f1", "artifact_id": "dom_replay",
    })

    assert context.is_error is False
    assert context.structured_content["gate"]["verdict"] == "ACCEPTED"
    assert context.structured_content["verification"]["verdict"] == "CONFIRMED"
    assert context.structured_content["replay"]["api_path"] == "/runs/run-mcp-e2e/replays/checkout.json.gz"
    assert repro.is_error is False and "checkout total mismatch" in repro.structured_content["content"]
    assert replay.is_error is False and replay.structured_content["content"]["events"][0]["type"] == "click"


def test_replay_projection_obeys_byte_budget_for_large_unicode_metadata():
    replay = {f"field-{index}": "😀" * 1200 for index in range(40)}
    projected, truncated = _safe_replay(replay)
    assert truncated is True
    assert isinstance(projected, dict)
    assert len(json.dumps(projected, ensure_ascii=False).encode("utf-8")) <= 64_000


@pytest.mark.asyncio
async def test_bug_report_diagnostic_tools_do_not_forward_api_error_bodies():
    async def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reports"):
            return httpx.Response(200, json={"reports": [{
                "id": "report-f1", "playwright_repro_path": "tests/repro/fail.spec.ts",
                "evidence": {"finding_id": "f1"},
            }]})
        assert request.url.path == "/runs/run-1/artifacts/tests/repro/fail.spec.ts"
        return httpx.Response(503, json={"detail": "internal filesystem path C:/private/secret"})

    server = create_mcp_server("https://oculus.test", transport=httpx.MockTransport(handle))
    context = await _call_tool(server, "get_bug_report_context", {"run_id": "run-1", "report_id": "report-f1"})
    artifact = await _call_tool(server, "get_bug_report_artifact", {
        "run_id": "run-1", "report_id": "report-f1", "artifact_id": "playwright_repro",
    })
    assert context.is_error is False and artifact.is_error is True
    combined = json.dumps([context.content[0].text, artifact.content[0].text])
    assert "internal filesystem path" not in combined
    assert "C:/private/secret" not in combined


@pytest.mark.asyncio
async def test_api_client_rejects_credentials_in_configured_url():
    with pytest.raises(ValueError, match="credentials"):
        OculusMcpApi("https://user:password@oculus.test")
    with pytest.raises(ValueError, match="HTTPS"):
        OculusMcpApi("http://oculus.example.com")


@pytest.mark.asyncio
async def test_stdio_process_performs_real_handshake_tool_call_and_shutdown():
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"status":"ok","service":"oculus-agent"}'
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
        args=["-c", "from oculus.mcp.server import run_stdio; run_stdio()"],
        env={
            "OCULUS_MCP_API_URL": f"http://127.0.0.1:{api_server.server_port}",
            "OCULUS_SKIP_DOTENV": "1",
        },
    )
    try:
        async with Client(stdio_client(host), read_timeout_seconds=10) as client:
            result = await client.call_tool("oculus_health", {})
        assert result.is_error is False
        assert result.structured_content == {"status": "ok", "service": "oculus-agent"}
    finally:
        api_server.shutdown()
        api_server.server_close()
        api_thread.join(timeout=2)
