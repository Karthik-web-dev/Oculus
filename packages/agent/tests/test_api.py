from __future__ import annotations

import base64
import io
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from oculus import api
from oculus.api import RunService
from oculus.cancellation import raise_if_cancelled
from oculus.run_store import RunStore
from oculus.vision.baselines import VisualBaselineStore
from oculus_contracts.models import Spec, Step
from oculus_contracts.models import TestCase as CaseModel
from fastapi.testclient import TestClient
from PIL import Image


def _sse_frames(text: str) -> list[tuple[int, dict]]:
    frames = []
    for frame in text.strip().split("\n\n"):
        fields = dict(line.split(":", 1) for line in frame.splitlines() if ":" in line)
        if "id" in fields and "data" in fields:
            frames.append(
                (int(fields["id"].strip()), json.loads(fields["data"].strip()))
            )
    return frames


def _configure_api(monkeypatch, tmp_path: Path, *, token: str = "") -> None:
    monkeypatch.setattr(
        api,
        "settings",
        SimpleNamespace(artifact_dir=tmp_path, allowed_domains=(), allow_private_targets=True, api_token=token),
    )
    monkeypatch.setattr(api, "run_service", RunService(tmp_path))
    monkeypatch.setattr(api, "visual_baselines", VisualBaselineStore(tmp_path))


def _visual_request(*, color: tuple[int, int, int] = (255, 255, 255)) -> dict:
    image = Image.new("RGB", (16, 12), color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return {
        "identity": {
            "application_id": "app-1", "deployment_id": "deployment-1", "route": "/catalog",
            "state_key": "empty", "profile_id": "desktop", "browser": "chromium",
            "browser_version": "146.0", "viewport": {"width": 1280, "height": 720},
        },
        "screenshot_png_base64": base64.b64encode(output.getvalue()).decode("ascii"),
    }


def test_fixture_run_sse_resume_run_index_and_artifact_urls(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        response = client.post(
            "/runs?mode=fixture",
            json={"url": "http://localhost:3100", "spec": "Fixture run"},
        )
        assert response.status_code == 202
        run_id = response.json()["run_id"]

        streamed = _sse_frames(client.get(f"/runs/{run_id}/events").text)
        sequences = [sequence for sequence, _ in streamed]
        assert len(streamed) == 60
        assert sequences == list(range(60))
        assert streamed[-1][1]["type"] == "run_completed"

        resumed = _sse_frames(
            client.get(f"/runs/{run_id}/events", headers={"Last-Event-ID": "24"}).text
        )
        assert [sequence for sequence, _ in resumed] == list(range(25, 60))

        detail = client.get(f"/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "completed"
        assert detail.json()["artifacts"]
        report = next(
            item
            for item in detail.json()["artifacts"]
            if item["path"] == "reports/bug_reports.json"
        )
        artifact = client.get(report["url"])
        assert artifact.status_code == 200
        assert json.loads(artifact.text)

        listed = client.get("/runs").json()
        assert listed["total"] == 1
        assert listed["items"][0]["run_id"] == run_id
        assert RunStore(tmp_path).get(run_id)["status"] == "completed"


def test_readiness_checks_database_and_artifact_storage(tmp_path, monkeypatch):
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok", "artifact_storage": "ok"}


def test_visual_baselines_are_authenticated_immutable_and_return_candidate_diff(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path, token="test-api-token")
    baseline = _visual_request()
    with TestClient(api.app) as client:
        assert client.post("/visual-baselines", json=baseline).status_code == 401
        headers = {"Authorization": "Bearer test-api-token"}
        response = client.post("/visual-baselines", json=baseline, headers=headers)
        assert response.status_code == 201
        assert response.json()["created"] is True
        assert client.post("/visual-baselines", json=baseline, headers=headers).status_code == 409

        candidate = _visual_request(color=(0, 0, 0))
        compared = client.post("/visual-baselines/compare", json=candidate, headers=headers)
        assert compared.status_code == 200
        body = compared.json()
        assert body["status"] == "DIFF"
        assert body["changed_pixel_ratio"] == 1.0
        diff = client.get(f"/visual-candidates/{body['candidate_id']}/diff", headers=headers)
        assert diff.status_code == 200
        assert diff.headers["content-type"] == "image/png"
        assert client.delete(
            f"/visual-candidates/{body['candidate_id']}/diff", headers=headers,
        ).status_code == 204
        assert client.get(f"/visual-candidates/{body['candidate_id']}/diff", headers=headers).status_code == 404
        baseline_id = response.json()["baseline_id"]
        assert client.delete(f"/visual-baselines/{baseline_id}", headers=headers).status_code == 204
        assert client.post("/visual-baselines/compare", json=baseline, headers=headers).json()["status"] == "INELIGIBLE"


def test_visual_baseline_absence_and_bad_candidate_are_safe(tmp_path, monkeypatch):
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        absent = client.post("/visual-baselines/compare", json=_visual_request())
        assert absent.status_code == 200
        assert absent.json()["status"] == "INELIGIBLE"
        payload = _visual_request()
        payload["screenshot_png_base64"] = "bad-base64"
        invalid = client.post("/visual-baselines", json=payload)
        assert invalid.status_code == 422


def test_visual_inspection_is_disabled_by_default_and_requires_vlm_route(tmp_path, monkeypatch):
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        request = _visual_request()
        request["surface"] = "canvas"
        assert client.post("/visual-inspections", json=request).status_code == 404
        monkeypatch.setattr(api, "settings", SimpleNamespace(
            artifact_dir=tmp_path, allowed_domains=(), allow_private_targets=True, api_token="",
            visual_inspection_enabled=True,
        ))
        assert client.post("/visual-inspections", json=request).status_code == 503


def test_visual_inspection_enabled_route_returns_hypothesis_not_bug(tmp_path, monkeypatch):
    _configure_api(monkeypatch, tmp_path)
    monkeypatch.setattr(api, "settings", SimpleNamespace(
        artifact_dir=tmp_path, allowed_domains=(), allow_private_targets=True, api_token="",
        visual_inspection_enabled=True,
    ))
    monkeypatch.setenv("OCULUS_MODEL_VLM_BASE_URL", "https://vlm.example/v1")
    monkeypatch.setenv("OCULUS_MODEL_VLM_NAME", "test-vision-model")

    class StubGateway:
        async def generate(self, **kwargs):
            assert kwargs["tier"] == "vlm"
            assert kwargs["max_tokens"] == 400
            return {
                "observation": "Canvas contains no visible chart line.",
                "confidence": 0.8,
                "supporting_observations": ["No line is visible."],
                "contradicting_observations": [],
            }

    monkeypatch.setattr(api, "ModelGateway", lambda _settings: StubGateway())
    request = _visual_request()
    request["surface"] = "canvas"
    with TestClient(api.app) as client:
        response = client.post("/visual-inspections", json=request)
    assert response.status_code == 200
    assert response.json()["status"] == "hypothesis"
    assert response.json()["observation"] == "Canvas contains no visible chart line."
    assert "bug" not in response.json()


def test_slack_status_is_authenticated_and_never_exposes_webhook_secret(tmp_path, monkeypatch):
    secret = "https://hooks.slack.com/services/T/B/private-token"
    monkeypatch.setattr(
        api,
        "settings",
        SimpleNamespace(artifact_dir=tmp_path, allowed_domains=(), allow_private_targets=True,
                        api_token="api-secret", slack_webhook_url=secret),
    )
    monkeypatch.setattr(api, "run_service", RunService(tmp_path))
    with TestClient(api.app) as client:
        assert client.get("/integrations/slack").status_code == 401
        response = client.get("/integrations/slack", headers={"Authorization": "Bearer api-secret"})
    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert secret not in response.text


def test_jira_status_is_authenticated_and_never_exposes_credentials(tmp_path, monkeypatch):
    secret = "private-jira-api-token"
    monkeypatch.setattr(api, "settings", SimpleNamespace(
        artifact_dir=tmp_path, allowed_domains=(), allow_private_targets=True, api_token="api-secret",
        jira_enabled=True, jira_base_url="https://oculus.atlassian.net", jira_email="bot@example.test",
        jira_api_token=secret, jira_project_key="OCULUS", jira_issue_type="Bug",
    ))
    monkeypatch.setattr(api, "run_service", RunService(tmp_path))
    with TestClient(api.app) as client:
        assert client.get("/integrations/jira").status_code == 401
        response = client.get("/integrations/jira", headers={"Authorization": "Bearer api-secret"})
    assert response.status_code == 200
    assert response.json()["provider"] == "jira"
    assert response.json()["enabled"] is True
    assert secret not in response.text
    assert "jira_api_token" not in response.text


def test_test_plan_history_is_authenticated_application_scoped_and_metadata_only(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path, token="plan-api-token")
    with TestClient(api.app) as client:
        app_record = api.run_service.store.create_application("Plan shop", "https://plan.example", "Checkout")
        api.run_service.store.create("plan-history-run", app_record["url"], app_record["spec"],
                                     application_id=app_record["id"])
        api.run_service.store.update("plan-history-run", status="completed")
        api.run_service.store.record_test_plan(
            "plan-history-run", application_revision=app_record["revision"], spec_fingerprint="spec",
            surface_fingerprint="surface", surface_complete=True,
            test_cases=[{"id": "checkout", "steps": [{"private": "not returned"}]}],
            dependency_provenance=[{"test_id": "checkout", "surfaces": ["anonymous:/checkout"],
                                    "complete": True}],
            dependencies_complete=True,
        )

        path = f"/applications/{app_record['id']}/test-plans"
        assert client.get(path).status_code == 401
        headers = {"Authorization": "Bearer plan-api-token"}
        history = client.get(path, headers=headers)
        assert history.status_code == 200
        assert history.json()["total"] == 1
        assert history.json()["items"][0]["case_count"] == 1
        assert "test_cases" not in history.json()["items"][0]
        assert "not returned" not in history.text
        assert client.get(f"{path}/latest", headers=headers).json()["run_id"] == "plan-history-run"
        assert client.get("/applications/unknown/test-plans", headers=headers).status_code == 404


def test_reusable_plan_loader_uses_postgres_then_app_scoped_redis(tmp_path, monkeypatch):
    from oculus.cache import RedisCache

    class MemoryRedis:
        def __init__(self):
            self.values = {}

        def get(self, key):
            return self.values.get(key)

        def set(self, key, value, ex):
            self.values[key] = value

        def delete(self, *keys):
            return sum(self.values.pop(key, None) is not None for key in keys)

    redis_cache = RedisCache(client=MemoryRedis())
    monkeypatch.setattr(api, "cache", redis_cache)
    service = RunService(tmp_path)
    app_record = service.store.create_application("Cached plan", "https://cached-plan.example", "Checkout")
    service.store.create("cached-plan-run", app_record["url"], "Checkout", application_id=app_record["id"])
    service.store.update("cached-plan-run", status="completed")
    service.store.record_test_plan(
        "cached-plan-run", application_revision=app_record["revision"],
        spec_fingerprint="normalized", surface_fingerprint="surface", surface_complete=True,
        test_cases=[{"id": "checkout", "dependency_surfaces": ["anonymous:/checkout"],
                     "dependencies_complete": True}],
        dependency_provenance=[{"test_id": "checkout", "surfaces": ["anonymous:/checkout"],
                                "complete": True}],
        dependencies_complete=True, plan_schema_version=2,
    )

    from_database, key = service._load_reusable_test_plan(
        app_record["id"], app_record["revision"], None, "Checkout",
    )
    from_redis, redis_key = service._load_reusable_test_plan(
        app_record["id"], app_record["revision"], None, "Checkout",
    )
    assert key == redis_key
    assert from_database["candidate_source"] == "postgres"
    assert from_redis["candidate_source"] == "redis"
    assert redis_cache.stats["hit"] == 1


@pytest.mark.asyncio
async def test_completed_live_run_persists_compatible_plan_snapshot(tmp_path, monkeypatch):
    from oculus_contracts.artifacts import RunArtifactLayout

    service = RunService(tmp_path)
    app_record = service.store.create_application("Run plan", "https://run-plan.example", "Checkout")
    service.store.create("live-plan-run", app_record["url"], app_record["spec"],
                         application_id=app_record["id"], mode="real")
    service.screencasts["live-plan-run"] = api.ScreencastHub("live-plan-run")

    def write_completed_state(_components, *, output_dir, run_id, **_kwargs):
        layout = RunArtifactLayout(Path(output_dir) / "runs", run_id).initialize()
        layout.write_state({
            "complete": True,
            "spec": {"description": "Checkout", "journeys": [], "claims": [],
                     "entities": [], "validation_rules": [], "roles": []},
            "app_graph": {"adjacency": {}, "nodes": [{
                "id": "checkout", "url": "https://run-plan.example/checkout",
                "signature": "checkout-state", "captured": True,
            }], "edges": []},
            "test_cases": [{
                "id": "checkout-case", "journey": "Checkout", "description": "Checkout works",
                "steps": [], "expected": "Order completes", "claim_ids": [],
                "category": "journey", "source": "spec",
                "dependency_surfaces": ["anonymous:/checkout"], "dependencies_complete": True,
            }],
        })

    monkeypatch.setattr(api, "build_live_components", lambda **_kwargs: {})
    monkeypatch.setattr(api, "run_supervisor", write_completed_state)
    await service._execute(
        "live-plan-run", api.CreateRunRequest(url=app_record["url"], spec=app_record["spec"]), "real",
        lambda _frame: None, lambda _action: None, application_id=app_record["id"],
        application_revision=app_record["revision"],
    )
    snapshot = service.store.get_test_plan("live-plan-run")
    assert snapshot is not None
    assert snapshot["dependencies_complete"] is True
    assert snapshot["surface_complete"] is True
    assert snapshot["dependency_provenance"][0]["surfaces"] == ["anonymous:/checkout"]


def test_browser_session_exchange_cookie_csrf_marker_and_logout(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_API_TOKEN", "api-secret-for-session-test")
    _configure_api(monkeypatch, tmp_path, token="api-secret-for-session-test")
    with TestClient(api.app) as client:
        assert client.get("/integrations/slack").status_code == 401
        assert client.post("/auth/session", json={"token": "wrong"}).status_code == 401

        login = client.post("/auth/session", json={"token": "api-secret-for-session-test"})
        assert login.status_code == 200
        cookie_header = login.headers["set-cookie"].lower()
        assert "httponly" in cookie_header
        assert "samesite=strict" in cookie_header
        assert "secure" not in cookie_header  # Local HTTP remains usable.

        assert client.get("/integrations/slack").status_code == 401
        status = client.get("/integrations/slack", headers={"X-Oculus-Session": "1"})
        assert status.status_code == 200
        assert client.get("/auth/session", headers={"X-Oculus-Session": "1"}).json() == {"authenticated": True}

        logout = client.delete("/auth/session", headers={"X-Oculus-Session": "1"})
        assert logout.status_code == 200
        assert client.get("/integrations/slack", headers={"X-Oculus-Session": "1"}).status_code == 401


def test_production_startup_rejects_missing_security_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(
        api,
        "settings",
        SimpleNamespace(artifact_dir=tmp_path, deployment_mode="production", api_token="",
                        database_url="sqlite:///bad.db", allow_private_targets=True),
    )
    with pytest.raises(RuntimeError, match="OCULUS_API_TOKEN"):
        api.validate_production_configuration(api.settings)


def test_application_registry_links_runs_and_exposes_persistent_bug_timeline(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        created = client.post("/applications", json={
            "name": "QA Shop", "url": "http://localhost:3100/",
            "environment": "staging", "spec": "Check checkout",
            "critical_paths": ["/checkout"],
        })
        assert created.status_code == 201
        application = created.json()
        assert application["name"] == "QA Shop"
        assert application["environment"] == "staging"
        assert application["critical_paths"] == ["/checkout"]

        runs = client.get("/applications").json()
        assert runs["total"] == 1
        assert runs["items"][0]["id"] == application["id"]

        response = client.post("/runs?mode=fixture", json={
            "url": "http://localhost:3100/", "spec": "Check checkout",
            "application_id": application["id"],
        })
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        client.get(f"/runs/{run_id}/events")
        detail = client.get(f"/runs/{run_id}").json()
        assert detail["application_id"] == application["id"]
        assert detail["mode"] == "fixture"

        fixture_bugs = client.get(f"/bugs?application_id={application['id']}").json()
        assert fixture_bugs["total"] == 0

        api.run_service.store.create(
            "live-evidence-run", "http://localhost:3100/", "Check checkout",
            application_id=application["id"], mode="real",
        )
        api.run_service.store.update("live-evidence-run", status="completed")
        api.run_service.store.record_bug_reports("live-evidence-run", [{
            "id": "live-report", "severity": "P1", "title": "Checkout total differs",
            "category": "functional", "oracle_id": "spec-assertion",
            "symptom_signature": "Checkout total after discount is too high",
            "expected": "$10", "actual": "$12", "affected_paths": ["/checkout"],
        }])
        bugs = client.get(f"/bugs?application_id={application['id']}").json()
        assert bugs["total"] > 0
        bug = bugs["items"][0]
        assert bug["occurrence_count"] == 1
        assert bug["occurrences"][0]["run_id"] == "live-evidence-run"
        assert client.get(f"/bugs/{bug['id']}").json()["timeline"]
        triaged = client.patch(f"/bugs/{bug['id']}/status", json={"status": "IN_PROGRESS"})
        assert triaged.status_code == 200
        assert triaged.json()["timeline"][-1]["event_type"] == "STATUS_CHANGED"
        unsupported_resolution = client.patch(f"/bugs/{bug['id']}/status", json={"status": "RESOLVED"})
        assert unsupported_resolution.status_code == 400
        retained = client.delete("/runs/live-evidence-run")
        assert retained.status_code == 409
        assert client.get("/runs/live-evidence-run").status_code == 200


def test_registered_application_rejects_foreign_run_target(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        application = client.post("/applications", json={
            "name": "QA Shop", "url": "http://localhost:3100/",
            "spec": "Exercise the app",
        }).json()
        response = client.post("/runs", json={
            "url": "http://127.0.0.1:3100/", "spec": "Exercise the app",
            "application_id": application["id"],
        })
        assert response.status_code == 400
        assert "outside the registered application URL" in response.json()["detail"]
        assert not list((tmp_path / "runs").glob("*"))
        missing = client.post("/runs", json={
            "url": "http://localhost:3100/", "spec": "Exercise the app",
            "application_id": "missing-application",
        })
        assert missing.status_code == 404
        assert not list((tmp_path / "runs").glob("*"))


def test_application_updates_and_deployment_routes_are_revisioned_and_idempotent(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        created = client.post("/applications", json={
            "name": "QA Shop", "url": "http://localhost:3100/", "spec": "Check checkout",
        })
        assert created.status_code == 201
        application_id = created.json()["id"]
        assert created.json()["revision"] == 1

        updated = client.patch(f"/applications/{application_id}", json={"name": "Shop staging"})
        assert updated.status_code == 200
        assert updated.json()["revision"] == 2
        assert updated.json()["name"] == "Shop staging"

        deployment = {
            "deployment_key": "build-2026-12-16",
            "target_url": "http://localhost:3100/",
            "environment": "staging",
            "source_revision": "abc123",
        }
        first = client.post(f"/applications/{application_id}/deployments", json=deployment)
        retry = client.post(f"/applications/{application_id}/deployments", json=deployment)
        assert first.status_code == retry.status_code == 201
        assert first.json() == retry.json()
        assert client.get(f"/applications/{application_id}/deployments").json()["items"] == [first.json()]
        conflict = client.post(f"/applications/{application_id}/deployments", json={
            **deployment, "target_url": "http://localhost:3200/",
        })
        assert conflict.status_code == 409


def test_schedule_api_and_deployment_run_trigger_are_durable_and_deduplicated(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    starts = []

    def record_start(request, mode, **kwargs):
        starts.append((str(request.url), mode, kwargs))
        return {"run_id": "triggered-run", "application_id": request.application_id, "mode": mode, "status": "queued"}

    monkeypatch.setattr(api.run_service, "start", record_start)
    with TestClient(api.app) as client:
        app = client.post("/applications", json={
            "name": "QA Shop", "url": "http://localhost:3100/", "spec": "Check checkout",
        }).json()
        schedule = client.post("/schedules", json={
            "application_id": app["id"], "interval_seconds": 300, "timezone": "UTC",
        })
        assert schedule.status_code == 201
        assert client.get(f"/schedules?application_id={app['id']}").json()["items"][0]["id"] == schedule.json()["id"]
        schedule_id = schedule.json()["id"]
        edited = client.patch(f"/schedules/{schedule_id}", json={
            "interval_seconds": 600, "timezone": "Asia/Kolkata",
        })
        assert edited.status_code == 200
        assert edited.json()["interval_seconds"] == 600
        assert edited.json()["timezone"] == "Asia/Kolkata"
        paused = client.patch(f"/schedules/{schedule_id}", json={"enabled": False})
        assert paused.json()["enabled"] is False
        resumed = client.patch(f"/schedules/{schedule_id}", json={"enabled": True})
        assert resumed.json()["enabled"] is True
        assert client.patch("/schedules/missing", json={"enabled": False}).status_code == 404
        assert client.patch(f"/schedules/{schedule_id}", json={"timezone": "Mars/Base"}).status_code == 422
        assert client.patch(f"/schedules/{schedule_id}", json={}).status_code == 422
        invalid_tz = client.post("/schedules", json={
            "application_id": app["id"], "interval_seconds": 300, "timezone": "Mars/Base",
        })
        assert invalid_tz.status_code == 422
        assert client.delete(f"/schedules/{schedule_id}").status_code == 204

        deployment = client.post(f"/applications/{app['id']}/deployments", json={
            "deployment_key": "build-trigger", "target_url": app["url"],
            "environment": "staging",
        }).json()
        triggered = client.post(f"/applications/{app['id']}/deployments/{deployment['id']}/runs")
        assert triggered.status_code == 202
        assert starts[0][1] == "real"
        assert starts[0][2] == {
            "trigger_key": f"deployment:{deployment['id']}",
            "deployment_id_override": deployment["id"],
        }


def test_bug_verification_endpoint_persists_pass_and_resolves_from_matching_deployment(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    from oculus.reporter import repro

    with TestClient(api.app) as client:
        application = client.post("/applications", json={
            "name": "QA Shop", "url": "http://localhost:3100/", "spec": "Check checkout",
        }).json()
        deployment = client.post(f"/applications/{application['id']}/deployments", json={
            "deployment_key": "verify-build", "target_url": application["url"], "environment": "staging",
        }).json()
        store = api.run_service.store
        store.create("verify-run", application["url"], "Check checkout", application_id=application["id"],
                     deployment_id=deployment["id"], mode="real")
        store.update("verify-run", status="completed")
        bug = store.record_bug_reports("verify-run", [{
            "id": "checkout", "severity": "P1", "title": "Checkout total differs",
            "category": "functional", "oracle_id": "spec-assertion",
            "symptom_signature": "Checkout total is high", "expected": "$10", "actual": "$12",
            "affected_paths": ["/checkout"],
        }])[0]
        repro_path = tmp_path / "runs" / "verify-run" / "tests" / "repro" / f"{bug['id']}.spec.ts"
        repro_path.parent.mkdir(parents=True)
        repro_path.write_text("test('fixed', async () => {});", encoding="utf-8")
        monkeypatch.setattr(repro, "verify_repro", lambda *args, **kwargs: repro.VerifyResult(
            bug_id=bug["id"], status=repro.VerifyStatus.PASS,
            base_url=str(args[1]), repro_path=repro_path, output_tail="PASS: token=hidden",
        ))

        response = client.post(f"/bugs/{bug['id']}/verify", json={
            "deployment_id": deployment["id"],
        })

        assert response.status_code == 200
        assert response.json()["status"] == "RESOLVED"
        assert response.json()["last_verified_at"] is not None
        assert response.json()["verifications"][0]["status"] == "PASS"
        assert "[REDACTED]" in response.json()["verifications"][0]["output_tail"]


def test_fixture_mode_rejects_incremental_scan_without_creating_run_artifacts(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        response = client.post("/runs?mode=fixture", json={
            "url": "http://localhost:3100", "spec": "Fixture scan",
            "scan_mode": "incremental",
        })
    assert response.status_code == 400
    assert not (tmp_path / "runs").exists()


def test_stopping_a_run_marks_it_cancelled_and_ends_its_event_stream(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    started = Event()

    def run_until_cancelled(_components, *, run_id, **_kwargs):
        started.set()
        while True:
            raise_if_cancelled(run_id)
            time.sleep(0.01)

    monkeypatch.setattr(api, "build_live_components", lambda **_kwargs: {})
    monkeypatch.setattr(api, "run_supervisor", run_until_cancelled)
    with TestClient(api.app) as client:
        run_id = client.post("/runs", json={"url": "http://localhost:3100", "spec": "Stop me"}).json()["run_id"]
        assert started.wait(timeout=10)
        assert client.post(f"/runs/{run_id}/cancel").json()["status"] == "cancelling"
        # The stream only closes once the run has a final status.
        events = [event for _, event in _sse_frames(client.get(f"/runs/{run_id}/events").text)]
        detail = client.get(f"/runs/{run_id}").json()

    assert events[-1]["payload"] == {"code": "run_cancelled", "message": "Run stopped by user"}
    assert detail["status"] == "cancelled"
    assert detail["error"] == "Stopped by user"


def test_stopping_a_run_left_by_an_earlier_api_process_cancels_it_at_once(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    api.run_service.store.create("orphan", "http://localhost:3100", "Interrupted run")
    api.run_service.store.update("orphan", status="running")
    with TestClient(api.app) as client:
        assert client.post("/runs/orphan/cancel").json() == {"run_id": "orphan", "status": "cancelled"}
        assert client.get("/runs/orphan").json()["status"] == "cancelled"


def test_real_run_start_and_api_token_protection(tmp_path, monkeypatch):
    _configure_api(monkeypatch, tmp_path, token="local-test-token")
    monkeypatch.setenv("OCULUS_API_TOKEN", "local-test-token")

    journey = CaseModel(
        id="api-journey",
        journey="Continue",
        description="Click the Continue button.",
        expected="The target remains available.",
        steps=[Step(action="click", locator='role=button[name="Continue"]'),
               Step(action="assert", value="Target ready")],
    )

    def parse_spec_without_provider(_self, description: str) -> Spec:
        # Keep this API integration test independent of model-provider credentials.
        return Spec(description=description, journeys=[journey])

    monkeypatch.setattr(
        "oculus.supervisor.live_components.LiveSpecParser.parse",
        parse_spec_without_provider,
    )
    monkeypatch.setattr(
        "oculus.supervisor.live_components.LivePlaybook.generate",
        lambda _self, _spec: [],
    )

    class TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<!doctype html><title>API target</title><h1>Target ready</h1><button>Continue</button>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            return

    target_server = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
    target_thread = Thread(target=target_server.serve_forever, daemon=True)
    target_thread.start()
    target_url = f"http://127.0.0.1:{target_server.server_port}"
    try:
        with TestClient(api.app) as client:
            assert client.get("/health").status_code == 200
            request = {"url": target_url, "spec": "Real run"}
            assert client.post("/runs", json=request).status_code == 401

            headers = {"Authorization": "Bearer local-test-token"}
            response = client.post("/runs", json=request, headers=headers)
            assert response.status_code == 202
            run_id = response.json()["run_id"]
            events = client.get(f"/runs/{run_id}/events", headers=headers)
            frames = _sse_frames(events.text)
            assert [sequence for sequence, _ in frames] == list(range(len(frames)))
            event_types = [event["type"] for _, event in frames]
            assert event_types[0] == "run_started"
            assert "phase_changed" in event_types
            assert "agent_active" in event_types
            assert "page_discovered" in event_types
            assert "action" in event_types
            assert event_types[-1] == "run_completed"
            assert "error" not in event_types
            action = next(event for _, event in frames if event["type"] == "action")
            assert action["payload"]["action"] == "click"
            assert action["payload"]["rationale"]
            resumed = client.get(
                f"/runs/{run_id}/events",
                headers={**headers, "Last-Event-ID": "0"},
            )
            assert [sequence for sequence, _ in _sse_frames(resumed.text)] == list(
                range(1, len(frames))
            )
            detail = client.get(f"/runs/{run_id}", headers=headers).json()
            assert detail["status"] == "completed"
            assert detail["summary"]["app_graph"]["nodes"]
            assert detail["summary"]["test_results"][0]["verdict"] == "PASS"
            assert detail["summary"]["test_results"][0]["evidence"]["actual"] == 'The page showed "Target ready".'
    finally:
        target_server.shutdown()
        target_server.server_close()
        target_thread.join(timeout=2)


def test_reports_endpoint_serves_reports_with_their_gate_and_red_team_results(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        assert client.get("/runs/does-not-exist/reports").status_code == 404
        run_id = client.post("/runs?mode=fixture", json={"url": "http://localhost:3100", "spec": "Fixture run"}).json()["run_id"]
        client.get(f"/runs/{run_id}/events")  # drain the stream: the run has finished

        body = client.get(f"/runs/{run_id}/reports").json()
        assert set(body) == {"reports", "gates", "verifications"}
        assert body["reports"] and body["gates"] and body["verifications"]
        gated = {gate["finding_id"] for gate in body["gates"]}
        reviewed = {result["finding_id"] for result in body["verifications"]}
        for report in body["reports"]:  # every card can show its gate and Red Team chips
            assert report["evidence"]["finding_id"] in gated & reviewed


def test_reports_endpoint_says_when_a_run_has_not_filed_reports(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    api.run_service.store.create("run-unfinished", "http://localhost:3100", "spec")
    with TestClient(api.app) as client:
        assert client.get("/runs/run-unfinished/reports").status_code == 409


def test_replay_endpoint_serves_a_saved_case_replay_gzipped(tmp_path, monkeypatch):
    import gzip

    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    api.run_service.store.create("run-replay", "http://localhost:3100", "spec")
    replays = api.run_service.store.runs_root / "run-replay" / "replays"
    replays.mkdir(parents=True)
    (replays / "case-1.json.gz").write_bytes(gzip.compress(json.dumps({"events": [1, 2]}).encode()))
    with TestClient(api.app) as client:
        response = client.get("/runs/run-replay/replays/case-1.json.gz")
        assert response.status_code == 200 and response.json() == {"events": [1, 2]}
        assert response.headers["content-encoding"] == "gzip"
        assert client.get("/runs/run-replay/replays/missing.json.gz").status_code == 404
        assert client.get("/runs/run-replay/replays/..%2Fstate.json").status_code in {400, 404}
        assert client.get("/runs/run-replay/replays/notes.txt").status_code == 400
        assert client.get("/runs/nope/replays/case-1.json.gz").status_code == 404


def test_run_comparison_reports_observed_metrics_and_withholds_claim_when_finding_is_missed(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    store = api.run_service.store
    application = store.create_application("Compare shop", "https://compare.example", "Compare checkout")
    deployment = store.record_deployment(
        application["id"], deployment_key="release-1", target_url=application["url"],
        environment="staging",
    )

    def create_completed_run(run_id, scan_mode, state):
        store.create(run_id, application["url"], application["spec"], application_id=application["id"],
                     deployment_id=deployment["id"], mode="real", scan_mode=scan_mode)
        store.update(run_id, status="completed")
        run_dir = store.runs_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

    full_state = {
        "complete": True,
        "test_cases": [{"id": "a"}, {"id": "b"}],
        "test_results": [{"test_id": "a", "verdict": "PASS"}, {"test_id": "b", "verdict": "FAIL"}],
        "bugs_found": [{"id": "checkout"}],
        "findings": [{"id": "finding-1"}],
        "metrics": {"run_seconds": 20.0, "llm_calls": 12, "tokens_used": 1600,
                    "estimated_cost_usd": 0.03, "test_plan_reused": False},
        "incremental_analysis": {"requested_mode": "full", "selected_count": 2, "skipped_count": 0,
                                  "fallback_reasons": ["full_scan_requested"],
                                  "surface_changes": {"unknown": []}},
    }
    incremental_state = {
        "complete": True,
        "test_cases": [{"id": "a"}, {"id": "b"}],
        "test_results": [{"test_id": "a", "verdict": "PASS"}],
        "bugs_found": [],
        "findings": [],
        "metrics": {"run_seconds": 8.0, "llm_calls": 5, "tokens_used": 600,
                    "estimated_cost_usd": 0.01, "test_plan_reused": True,
                    "test_plan_candidate_source": "redis", "test_plan_source_run_id": "compare-full"},
        "incremental_analysis": {"requested_mode": "incremental", "execution_mode": "incremental",
                                  "selected_count": 1, "skipped_count": 1,
                                  "fallback_reasons": [], "surface_changes": {"unknown": ["anonymous:/cart"]}},
    }
    create_completed_run("compare-full", "full", full_state)
    create_completed_run("compare-incremental", "incremental", incremental_state)
    store.record_bug_reports("compare-full", [{
        "id": "checkout", "severity": "P1", "title": "Checkout total differs", "category": "functional",
        "oracle_id": "spec-assertion", "symptom_signature": "Total differs", "expected": "$10", "actual": "$12",
        "affected_paths": ["/checkout"],
    }])

    with TestClient(api.app) as client:
        response = client.get(
            f"/applications/{application['id']}/run-comparisons",
            params={"full_run_id": "compare-full", "incremental_run_id": "compare-incremental"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["full"]["executed_case_count"] == 2
    assert body["incremental"]["executed_case_count"] == 1
    assert body["incremental"]["outcomes"] == {"PASS": 1, "FAIL": 0, "INCONCLUSIVE": 0}
    assert body["incremental"]["cache"]["candidate_source"] == "redis"
    assert body["incremental"]["selection"]["unknown_surfaces"] == ["anonymous:/cart"]
    assert body["comparison"]["observed_case_savings_fraction"] == 0.5
    assert body["comparison"]["detection_parity"] is False
    assert body["comparison"]["validated_case_savings_fraction"] is None
    assert body["comparison"]["savings_claim_eligible"] is False
    assert len(body["comparison"]["missed_bug_ids"]) == 1


def test_run_comparison_rejects_cross_application_and_wrong_scan_mode(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    store = api.run_service.store
    app_one = store.create_application("One", "https://one.example", "Spec")
    app_two = store.create_application("Two", "https://two.example", "Spec")
    store.create("compare-full-one", app_one["url"], "Spec", application_id=app_one["id"], scan_mode="full")
    store.update("compare-full-one", status="completed")
    store.create("compare-full-two", app_one["url"], "Spec", application_id=app_one["id"], scan_mode="full")
    store.update("compare-full-two", status="completed")
    store.create("compare-fixture", app_one["url"], "Spec", application_id=app_one["id"],
                 mode="fixture", scan_mode="incremental")
    store.update("compare-fixture", status="completed")
    store.create("compare-incremental-two", app_two["url"], "Spec", application_id=app_two["id"], scan_mode="incremental")
    store.update("compare-incremental-two", status="completed")
    with TestClient(api.app) as client:
        cross_app = client.get(
            f"/applications/{app_one['id']}/run-comparisons",
            params={"full_run_id": "compare-full-one", "incremental_run_id": "compare-incremental-two"},
        )
        wrong_mode = client.get(
            f"/applications/{app_one['id']}/run-comparisons",
            params={"full_run_id": "compare-full-one", "incremental_run_id": "compare-full-two"},
        )
        fixture_side = client.get(
            f"/applications/{app_one['id']}/run-comparisons",
            params={"full_run_id": "compare-full-one", "incremental_run_id": "compare-fixture"},
        )
    assert cross_app.status_code == 404
    assert wrong_mode.status_code == 422
    assert fixture_side.status_code == 422


def test_run_comparison_keeps_missing_metrics_unknown_and_refuses_zero_case_claim(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    store = api.run_service.store
    application = store.create_application("Empty compare", "https://empty.example", "Spec")
    deployment = store.record_deployment(
        application["id"], deployment_key="empty-release", target_url=application["url"], environment="test",
    )
    for run_id, mode in (("empty-full", "full"), ("empty-incremental", "incremental")):
        store.create(run_id, application["url"], "Spec", application_id=application["id"],
                     deployment_id=deployment["id"], scan_mode=mode)
        store.update(run_id, status="completed")
        run_dir = store.runs_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "state.json").write_text(json.dumps({
            "complete": True, "test_cases": [], "test_results": [], "bugs_found": [],
            "incremental_analysis": {"selected_count": 0, "skipped_count": 0, "fallback_reasons": []},
        }), encoding="utf-8")
    (store.runs_root / "empty-incremental" / "state.json").write_text("{", encoding="utf-8")
    with TestClient(api.app) as client:
        response = client.get(
            f"/applications/{application['id']}/run-comparisons",
            params={"full_run_id": "empty-full", "incremental_run_id": "empty-incremental"},
        )
    body = response.json()
    assert response.status_code == 200
    assert body["full"]["duration_seconds"] is None
    assert "duration_seconds_unknown" in body["full"]["unknown_metrics"]
    assert body["comparison"]["observed_case_savings_fraction"] is None
    assert body["comparison"]["savings_claim_eligible"] is False
    assert "state_summary_invalid" in body["incremental"]["unknown_metrics"]


def test_run_comparison_allows_claim_only_with_parity_and_same_deployment(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    store = api.run_service.store
    application = store.create_application("Parity shop", "https://parity.example", "Spec")
    deployment = store.record_deployment(
        application["id"], deployment_key="parity-release", target_url=application["url"], environment="test",
    )
    for run_id, mode, case_count in (("parity-full", "full", 2), ("parity-inc", "incremental", 1)):
        store.create(run_id, application["url"], "Spec", application_id=application["id"],
                     deployment_id=deployment["id"], scan_mode=mode)
        store.update(run_id, status="completed")
        run_dir = store.runs_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "state.json").write_text(json.dumps({
            "complete": True,
            "test_cases": [{"id": str(index)} for index in range(2)],
            "test_results": [{"test_id": str(index), "verdict": "PASS"} for index in range(case_count)],
            "bugs_found": [],
            "metrics": {},
            "incremental_analysis": {"selected_count": case_count, "skipped_count": 2 - case_count,
                                     "surface_changes": {"unknown": []}},
        }), encoding="utf-8")
    with TestClient(api.app) as client:
        response = client.get(
            f"/applications/{application['id']}/run-comparisons",
            params={"full_run_id": "parity-full", "incremental_run_id": "parity-inc"},
        )
    comparison = response.json()["comparison"]
    assert response.status_code == 200
    assert comparison["detection_parity"] is True
    assert comparison["same_deployment"] is True
    assert comparison["validated_case_savings_fraction"] == 0.5
    assert comparison["savings_claim_eligible"] is True


def test_run_comparison_endpoint_requires_authentication(tmp_path, monkeypatch):
    _configure_api(monkeypatch, tmp_path, token="comparison-api-token")
    with TestClient(api.app) as client:
        response = client.get(
            "/applications/unknown/run-comparisons",
            params={"full_run_id": "full", "incremental_run_id": "inc"},
        )
    assert response.status_code == 401


def test_run_listing_can_be_application_filtered_for_comparison_selection(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    store = api.run_service.store
    app_one = store.create_application("First", "https://first.example", "Spec")
    app_two = store.create_application("Second", "https://second.example", "Spec")
    store.create("first-app-run", app_one["url"], "Spec", application_id=app_one["id"])
    store.create("second-app-run", app_two["url"], "Spec", application_id=app_two["id"])
    with TestClient(api.app) as client:
        response = client.get("/runs", params={"application_id": app_one["id"], "limit": 100})
        missing = client.get("/runs", params={"application_id": "missing"})
    assert response.status_code == 200
    assert [item["run_id"] for item in response.json()["items"]] == ["first-app-run"]
    assert response.json()["total"] == 1
    assert missing.status_code == 404


def test_run_comparison_does_not_infer_detection_parity_from_missing_occurrences(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    store = api.run_service.store
    application = store.create_application("Evidence compare", "https://evidence.example", "Spec")
    deployment = store.record_deployment(
        application["id"], deployment_key="evidence-release", target_url=application["url"], environment="test",
    )
    for run_id, mode, report_ids in (
        ("evidence-full", "full", ["report-not-persisted"]),
        ("evidence-inc", "incremental", []),
    ):
        store.create(run_id, application["url"], "Spec", application_id=application["id"],
                     deployment_id=deployment["id"], scan_mode=mode)
        store.update(run_id, status="completed")
        run_dir = store.runs_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "state.json").write_text(json.dumps({
            "complete": True,
            "test_cases": [{"id": "case-1"}],
            "test_results": [{"test_id": "case-1", "verdict": "PASS"}],
            "bugs_found": [{"id": report_id} for report_id in report_ids],
            "metrics": {},
            "incremental_analysis": {"selected_count": 1, "skipped_count": 0, "fallback_reasons": []},
        }), encoding="utf-8")
    with TestClient(api.app) as client:
        response = client.get(
            f"/applications/{application['id']}/run-comparisons",
            params={"full_run_id": "evidence-full", "incremental_run_id": "evidence-inc"},
        )
    body = response.json()
    assert body["full"]["detection_evidence_complete"] is False
    assert body["comparison"]["detection_parity"] is None
    assert body["comparison"]["missed_bug_ids"] is None
    assert body["comparison"]["savings_claim_eligible"] is False


def test_run_comparison_marks_budget_limited_runs_partial_and_invalid_counts_unknown(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_API_TOKEN", raising=False)
    _configure_api(monkeypatch, tmp_path)
    store = api.run_service.store
    application = store.create_application("Partial compare", "https://partial.example", "Spec")
    deployment = store.record_deployment(
        application["id"], deployment_key="partial-release", target_url=application["url"], environment="test",
    )
    for run_id, mode, selected, budget_hit in (
        ("partial-full", "full", 1, False), ("partial-inc", "incremental", 1.5, True),
    ):
        store.create(run_id, application["url"], "Spec", application_id=application["id"],
                     deployment_id=deployment["id"], scan_mode=mode)
        store.update(run_id, status="completed")
        run_dir = store.runs_root / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "state.json").write_text(json.dumps({
            "complete": not budget_hit,
            "test_cases": [{"id": "case-1"}],
            "test_results": [{"test_id": "case-1", "verdict": "PASS"}],
            "bugs_found": [],
            "metrics": {"budget_exceeded": budget_hit},
            "incremental_analysis": {"selected_count": selected, "skipped_count": 0, "fallback_reasons": []},
        }), encoding="utf-8")
    with TestClient(api.app) as client:
        response = client.get(
            f"/applications/{application['id']}/run-comparisons",
            params={"full_run_id": "partial-full", "incremental_run_id": "partial-inc"},
        )
    body = response.json()
    assert body["incremental"]["complete_for_comparison"] is False
    assert body["incremental"]["selected_case_count"] is None
    assert body["incremental"]["executed_case_count"] is None
    assert body["comparison"]["detection_parity"] is None
    assert body["comparison"]["savings_claim_eligible"] is False
