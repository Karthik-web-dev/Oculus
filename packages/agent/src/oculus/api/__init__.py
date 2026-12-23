"""FastAPI interface for starting runs and reading their durable outputs."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import (
    Body,
    Cookie,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from oculus_contracts.artifacts import RunArtifactLayout
from oculus_contracts.models import (
    CreateApplicationRequest,
    CreateRunRequest,
    DeploymentCreateRequest,
    DeploymentWebhookRequest,
    RunEvent,
    ScheduleCreateRequest,
    ScheduleUpdateRequest,
    UpdateApplicationRequest,
    VerifyBugRequest,
    VisualBaselineCreateRequest,
    VisualCompareRequest,
    VisualInspectionRequest,
)
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from oculus.api.screencast import ScreencastHub
from oculus.auth import (
    SESSION_TTL_SECONDS,
    create_session_cookie,
    validate_session_cookie,
)
from oculus.cache import cache
from oculus.cancellation import RunCancelled
from oculus.cancellation import cancel as cancel_run_flag
from oculus.cancellation import clear as clear_cancellation
from oculus.config import settings, validate_production_configuration
from oculus.graph.build import run_supervisor
from oculus.integrations.outbox_worker import OutboxWorker
from oculus.integrations.webhooks import (
    parse_jira_resolution_event,
    parse_linear_resolution_event,
    verify_jira_webhook,
    verify_linear_webhook,
)
from oculus.models import ModelGateway, ModelSettings
from oculus.run_store import RunStore
from oculus.safety.budget import (
    configured_model_specs,
    release_run_budget,
    release_run_credentials,
)
from oculus.safety.guard import release_run_guard
from oculus.safety.target_policy import TargetPolicy, TargetPolicyError
from oculus.supervisor.live_components import build_live_components
from oculus.verification_worker import VerificationQueueWorker
from oculus.vision.baselines import VisualBaselineError, VisualBaselineStore
from oculus.vision.inspection import VisualInspectionService
from oculus.worker import RunQueueWorker

logger = logging.getLogger(__name__)
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
logging.getLogger("oculus").setLevel(logging.INFO)

app = FastAPI(title="Oculus QA API", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "Last-Event-ID", "X-Oculus-Session"],
)


def _configured_api_token() -> str:
    return str(os.environ.get("OCULUS_API_TOKEN", getattr(settings, "api_token", ""))).strip()


def _valid_bearer_token(authorization: str | None, expected: str) -> bool:
    scheme, separator, supplied = (authorization or "").partition(" ")
    return bool(
        expected and separator and scheme.lower() == "bearer"
        and hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
    )


def require_api_token(
    authorization: str | None = Header(default=None),
    oculus_session: str | None = Cookie(default=None),
    x_oculus_session: str | None = Header(default=None),
) -> None:
    """Require an API token or an authenticated, CSRF-marked browser session."""
    expected = _configured_api_token()
    if not expected:
        if getattr(settings, "deployment_mode", "development") == "production":
            raise HTTPException(status_code=503, detail="API authentication is not configured")
        return
    if _valid_bearer_token(authorization, expected):
        return
    if x_oculus_session == "1" and validate_session_cookie(expected, oculus_session, now=int(time.time())):
        return
    raise HTTPException(
        status_code=401,
        detail="A valid API token or browser session is required",
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.post("/auth/session")
async def create_browser_session(request: Request, response: Response, body: dict[str, Any]) -> dict[str, bool]:
    """Exchange a user-entered API token for a short-lived HttpOnly cookie."""
    expected = _configured_api_token()
    if not expected:
        if getattr(settings, "deployment_mode", "development") == "production":
            raise HTTPException(status_code=503, detail="API authentication is not configured")
        return {"authenticated": True}
    supplied = body.get("token")
    if not isinstance(supplied, str) or not _valid_bearer_token(f"Bearer {supplied}", expected):
        raise HTTPException(status_code=401, detail="Invalid API token")
    expires_at = int(time.time()) + SESSION_TTL_SECONDS
    secure = getattr(settings, "deployment_mode", "development") == "production" or request.url.scheme == "https"
    response.set_cookie(
        "oculus_session", create_session_cookie(expected, expires_at=expires_at),
        max_age=SESSION_TTL_SECONDS, httponly=True, secure=secure,
        samesite="strict", path="/",
    )
    return {"authenticated": True}


@app.get("/auth/session", dependencies=[Depends(require_api_token)])
async def browser_session_status() -> dict[str, bool]:
    return {"authenticated": True}


@app.delete("/auth/session")
async def delete_browser_session(response: Response) -> dict[str, bool]:
    response.delete_cookie("oculus_session", path="/", httponly=True, samesite="strict")
    return {"authenticated": False}


class RunService:
    """Coordinate asynchronous runs, relational history, and artifact storage."""

    def __init__(self, artifact_root: str | Path):
        self.store = RunStore(artifact_root, getattr(settings, "database_url", None))
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self.screencasts: dict[str, ScreencastHub] = {}

    def _load_reusable_test_plan(
        self,
        application_id: str,
        application_revision: int,
        deployment_id: str | None,
        request_spec: str,
    ) -> tuple[dict[str, Any] | None, str]:
        from oculus.incremental import TEST_PLAN_SCHEMA_VERSION, stable_fingerprint

        request_spec_fingerprint = stable_fingerprint(request_spec)
        cache_key = cache.key("test-plan", {
            "application_revision": application_revision,
            "deployment_id": deployment_id,
            "request_spec_fingerprint": request_spec_fingerprint,
            "plan_schema_version": TEST_PLAN_SCHEMA_VERSION,
        }, scope=application_id)
        candidate = cache.get_test_plan(
            cache_key, application_id=application_id, application_revision=application_revision,
            deployment_id=deployment_id, request_spec_fingerprint=request_spec_fingerprint,
            plan_schema_version=TEST_PLAN_SCHEMA_VERSION,
        )
        if candidate is not None:
            return {**candidate, "candidate_source": "redis"}, cache_key
        candidate = self.store.latest_test_plan_candidate(
            application_id,
            application_revision=application_revision,
            deployment_id=deployment_id,
            request_spec=request_spec,
            plan_schema_version=TEST_PLAN_SCHEMA_VERSION,
        )
        if candidate is None:
            return None, cache_key
        cache_entry = {**candidate, "request_spec_fingerprint": request_spec_fingerprint}
        cache.set_test_plan(cache_key, cache_entry)
        return {**candidate, "candidate_source": "postgres"}, cache_key

    def start(
        self, request: CreateRunRequest, mode: Literal["real", "fixture"],
        recording: str | None = None, *, trigger_key: str | None = None,
        deployment_id_override: str | None = None,
    ) -> dict[str, str]:
        """``recording``: the app whose recorded model answers the run uses instead of an API."""
        run_id = uuid4().hex
        application_id = request.application_id
        if application_id:
            application = self.store.get_application(application_id)
            if application is None:
                raise HTTPException(status_code=404, detail="Application not found")
            target = urlsplit(str(request.url))
            registered_urls = [application["url"]] + [
                item["target_url"] for item in self.store.list_deployments(application_id)
            ]
            in_scope = any(
                self.store._canonical_url(str(candidate)) == self.store._canonical_url(str(request.url))
                or (
                    urlsplit(str(candidate)).scheme == target.scheme
                    and urlsplit(str(candidate)).netloc.lower() == target.netloc.lower()
                    and target.path.startswith(urlsplit(str(candidate)).path.rstrip("/") + "/")
                )
                for candidate in registered_urls
            )
            if not in_scope:
                raise HTTPException(status_code=400, detail="Run target is outside the registered application URL")
        else:
            application_id = self.store.ensure_application_for_target(str(request.url), request.spec)
        run_mode = "recorded" if recording else mode
        if (request.profiles or request.auth_roles or request.fault_profiles or request.source_map_manifest) and mode != "real":
            raise HTTPException(
                status_code=400,
                detail="Browser profiles, authentication roles, fault campaigns, and source maps require the live browser pipeline",
            )
        if request.scan_mode == "incremental" and mode != "real":
            raise HTTPException(status_code=400, detail="Incremental scans require the live browser pipeline")
        deployment = self.store.current_deployment(application_id)
        deployment_id = None
        deployment_source_revision = None
        if deployment and self.store._canonical_url(deployment["target_url"]) == self.store._canonical_url(str(request.url)):
            deployment_id = deployment["id"]
            deployment_source_revision = deployment.get("source_revision")
        if deployment_id_override is not None:
            deployment_id = deployment_id_override
            matching = next((item for item in self.store.list_deployments(application_id)
                             if item["id"] == deployment_id_override), None)
            deployment_source_revision = matching.get("source_revision") if matching else None
        if request.source_map_manifest is not None:
            manifest = request.source_map_manifest
            if (deployment_id is None or manifest.deployment_id != deployment_id
                    or not deployment_source_revision
                    or manifest.source_revision != deployment_source_revision):
                raise HTTPException(
                    status_code=400,
                    detail="Source maps must match the exact registered deployment and source revision",
                )
        previous_deployment_id = self.store.latest_surface_deployment_id(application_id)
        application_state = self.store.get_application(application_id) or {}
        cache_key = cache.key("surface", {
            "application_revision": application_state.get("revision", 1),
            "deployment_id": deployment_id,
        }, scope=application_id)
        previous_surface_fingerprints = cache.get_or_load_json(
            cache_key, lambda: self.store.latest_surface_fingerprints(application_id), expected=dict,
        )
        payload = {
            **request.model_dump(mode="json"),
            "mode": mode,
            "recording": recording,
            "previous_surface_fingerprints": previous_surface_fingerprints,
            "deployment_id": deployment_id,
            "deployment_source_revision": deployment_source_revision,
            "previous_deployment_id": previous_deployment_id,
            "application_revision": int(application_state.get("revision", 1)),
        }
        run_id, _created = self.store.enqueue_run(
            run_id, str(request.url), request.spec, application_id=application_id,
            deployment_id=deployment_id, mode=run_mode, scan_mode=request.scan_mode,
            payload=payload, trigger_key=trigger_key,
            max_attempts=3 if mode == "real" else 1,
        )
        return {
            "run_id": run_id,
            "application_id": application_id,
            "mode": run_mode,
            "status": (self.store.get(run_id) or {}).get("status", "queued"),
            "events_url": f"/runs/{run_id}/events",
            "screencast_url": f"/runs/{run_id}/screencast",
            "detail_url": f"/runs/{run_id}",
            "artifacts_url": f"/runs/{run_id}/artifacts",
        }

    async def execute_verification_job(self, job: Mapping[str, Any]) -> None:
        """Run one durable external issue verification using the latest trusted app deployment."""
        bug_id = str(job["bug_id"])
        verification_id = str(job["verification_id"])
        bug = await asyncio.to_thread(self.store.get_bug, bug_id)
        if bug is None:
            raise ValueError("Verification bug no longer exists")
        deployments = await asyncio.to_thread(self.store.list_deployments, str(bug["application_id"]))
        deployment = next((item for item in deployments if item["id"] == job["deployment_id"]), None)
        if deployment is None:
            raise ValueError("Verification deployment is no longer available")
        target_request = CreateRunRequest(url=deployment["target_url"], spec="External issue fix verification")
        target_url = await _validate_target(target_request)

        from oculus.reporter.repro import (
            VerifyResult,
            VerifyStatus,
            find_repro,
            verify_repro,
        )

        source_run_id = str(job["run_id"]) if job.get("run_id") else None
        repro_path = None
        candidates = [source_run_id] if source_run_id else [item["run_id"] for item in reversed(bug["occurrences"])]
        for candidate in candidates:
            try:
                repro_path = find_repro(bug_id, run_dir=self.store.runs_root / candidate)
                source_run_id = candidate
                break
            except (FileNotFoundError, ValueError):
                if job.get("run_id"):
                    break
        run_dir = self.store.runs_root / source_run_id if source_run_id and repro_path else None
        try:
            result = await asyncio.to_thread(
                verify_repro, bug_id, target_url, run_dir=run_dir,
                runs_root=self.store.runs_root, timeout_s=120,
            )
        except Exception as exc:  # noqa: BLE001 - infra errors stay inconclusive, never fixes
            result = VerifyResult(
                bug_id=bug_id, status=VerifyStatus.ERROR, base_url=target_url,
                repro_path=repro_path, error=f"Verification could not run ({type(exc).__name__})",
            )
        output = _redact_verification_output(result.output_tail or result.error or "")
        completed = await asyncio.to_thread(
            self.store.complete_bug_verification, verification_id,
            status=result.status.value, output_tail=output,
            repro_path=str(result.repro_path) if result.repro_path else None,
        )
        if completed is None:
            raise RuntimeError("Queued verification attempt could not be completed")

    async def execute_job(self, job: dict[str, Any]) -> None:
        """Rebuild request-local live channels and execute one claimed durable job."""
        run_id = str(job["run_id"])
        payload = dict(job.get("payload") or {})
        request = CreateRunRequest.model_validate({
            "url": payload["url"], "spec": payload["spec"],
            "application_id": payload.get("application_id"),
            "scan_mode": payload.get("scan_mode", "full"),
            "profiles": payload.get("profiles", []),
            "auth_roles": payload.get("auth_roles", []),
            "fault_profiles": payload.get("fault_profiles", []),
            "source_map_manifest": payload.get("source_map_manifest"),
        })
        mode = payload.get("mode", "real")
        if mode not in {"real", "fixture"}:
            raise ValueError("Queued run mode is invalid")
        hub = ScreencastHub(run_id)
        self.screencasts[run_id] = hub
        self._tasks[run_id] = asyncio.current_task()
        event_loop = asyncio.get_running_loop()
        layout = RunArtifactLayout(self.store.runs_root, run_id).initialize()

        def publish_frame(frame: dict[str, Any]) -> None:
            event_loop.call_soon_threadsafe(hub.publish_frame, frame)

        def publish_action(action: dict[str, Any]) -> None:
            event_loop.call_soon_threadsafe(hub.publish_action, action)

        def publish_replay(update: dict[str, Any]) -> None:
            event_loop.call_soon_threadsafe(hub.publish_replay, update)

        def publish_clip(clip: dict[str, Any]) -> None:
            event_loop.call_soon_threadsafe(hub.publish_clip, clip)

        resume = layout.events_path.is_file() and bool(layout.events_path.stat().st_size)
        application_id = request.application_id
        application_revision = int(payload.get("application_revision", 1))
        reusable_plan: dict[str, Any] | None = None
        plan_cache_key = ""
        current_application = self.store.get_application(application_id) if application_id else None
        if (mode == "real" and not payload.get("recording") and application_id and current_application
                and int(current_application["revision"]) == application_revision):
            reusable_plan, plan_cache_key = self._load_reusable_test_plan(
                application_id, application_revision, payload.get("deployment_id"), request.spec,
            )
        await self._execute(
            run_id, request, mode, publish_frame, publish_action, publish_replay, publish_clip,
            payload.get("recording"), request.application_id, request.scan_mode,
            payload.get("previous_surface_fingerprints", {}), payload.get("deployment_id"),
            payload.get("previous_deployment_id"), resume,
            application_revision, reusable_plan, plan_cache_key,
            payload.get("deployment_source_revision"),
        )
        current = self.store.get(run_id) or {}
        if current.get("status") == "failed":
            raise RuntimeError(current.get("error") or "Run execution failed")

    async def _execute(
        self,
        run_id: str,
        request: CreateRunRequest,
        mode: Literal["real", "fixture"],
        publish_frame: Callable[[dict[str, Any]], None],
        publish_action: Callable[[dict[str, Any]], None],
        publish_replay: Callable[[dict[str, Any]], None] | None = None,
        publish_clip: Callable[[dict[str, Any]], None] | None = None,
        recording: str | None = None,
        application_id: str | None = None,
        scan_mode: str = "full",
        previous_surface_fingerprints: dict[str, str] | None = None,
        deployment_id: str | None = None,
        previous_deployment_id: str | None = None,
        resume: bool = False,
        application_revision: int = 1,
        reusable_test_plan: dict[str, Any] | None = None,
        reusable_test_plan_cache_key: str = "",
        deployment_source_revision: str | None = None,
    ) -> None:
        self.store.update(run_id, status="running")
        try:
            if mode == "fixture":
                from oculus.stubs import run_stub_demo

                await asyncio.to_thread(
                    run_stub_demo,
                    self.store.artifact_root,
                    run_id=run_id,
                )
            else:
                target_url = str(request.url)
                layout = RunArtifactLayout(self.store.runs_root, run_id)
                logger.info("Starting live run %s against %s", run_id, target_url)

                def run_recorded() -> None:
                    from oculus.recorded.runs import get_app, load_tape, use_tape

                    with use_tape(run_id, load_tape(recording), get_app(recording), layout):
                        run_graph()

                def run_graph() -> None:
                    components = build_live_components(
                        run_id=run_id,
                        target_url=target_url,
                        layout=layout,
                        on_screencast_frame=publish_frame,
                        on_action=publish_action,
                        on_replay=publish_replay,
                        on_clip=publish_clip,
                        followed_worker=lambda: self.screencasts[run_id].followed_worker,
                        auth_roles=request.auth_roles,
                        fault_profiles=request.fault_profiles,
                        source_map_manifest=(
                            request.source_map_manifest.model_dump(mode="json")
                            if request.source_map_manifest else None
                        ),
                        deployment_id=deployment_id,
                        source_revision=deployment_source_revision,
                    )
                    run_supervisor(
                        components,
                        target_url=target_url,
                        spec_description=request.spec,
                        output_dir=self.store.artifact_root,
                        run_id=run_id,
                        scan_mode=scan_mode,
                        profiles=[profile.model_dump(mode="json") for profile in request.profiles],
                        fault_profiles=request.fault_profiles,
                        fault_disposable_state=request.fault_disposable_state,
                        previous_surface_fingerprints=previous_surface_fingerprints,
                        deployment_id=deployment_id,
                        previous_deployment_id=previous_deployment_id,
                        application_id=application_id,
                        application_revision=application_revision,
                        reusable_test_plan=reusable_test_plan,
                        reusable_test_plan_cache_key=reusable_test_plan_cache_key,
                        resume=resume,
                    )

                await asyncio.to_thread(
                    run_recorded if recording else run_graph,
                )
            self.store.update(run_id, status="completed")
            reports_path = self.store.runs_root / run_id / "reports" / "bug_reports.json"
            is_live_target_run = mode == "real" and not recording
            if is_live_target_run and application_id:
                try:
                    state_path = self.store.runs_root / run_id / "state.json"
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                    from oculus_contracts.models import AppGraph

                    from oculus.incremental import (
                        TEST_PLAN_SCHEMA_VERSION,
                        fingerprint_surfaces,
                        surface_set_fingerprint,
                    )
                    from oculus.incremental import (
                        spec_fingerprint as plan_spec_fingerprint,
                    )

                    graph = AppGraph.model_validate(state.get("app_graph") or {})
                    fingerprints, _uncaptured = fingerprint_surfaces(graph.nodes)
                    self.store.record_surface_fingerprints(run_id, fingerprints)
                    cases = state.get("test_cases") or []
                    dependency_provenance = [{
                        "test_id": str(case.get("id") or ""),
                        "surfaces": sorted({str(item) for item in case.get("dependency_surfaces", [])}),
                        "complete": bool(case.get("dependencies_complete"))
                            and bool(case.get("dependency_surfaces")),
                    } for case in cases if isinstance(case, dict)]
                    dependencies_complete = (
                        bool(cases) and len(dependency_provenance) == len(cases)
                        and all(item["complete"] for item in dependency_provenance)
                    )
                    surface_fingerprint = surface_set_fingerprint(fingerprints, _uncaptured)
                    spec_fingerprint = plan_spec_fingerprint(state.get("spec") or {})
                    if state.get("complete") is True:
                        generated_cases_path = self.store.runs_root / run_id / "generated_test_cases.json"
                        try:
                            plan_cases = json.loads(generated_cases_path.read_text(encoding="utf-8"))
                        except (OSError, json.JSONDecodeError):
                            plan_cases = cases
                        self.store.record_test_plan(
                            run_id,
                            application_revision=application_revision,
                            spec_fingerprint=spec_fingerprint,
                            surface_fingerprint=surface_fingerprint,
                            surface_complete=bool(fingerprints) and not _uncaptured,
                            test_cases=plan_cases,
                            dependency_provenance=dependency_provenance,
                            dependencies_complete=dependencies_complete,
                            plan_schema_version=TEST_PLAN_SCHEMA_VERSION,
                        )
                    cache.delete_application(application_id)
                except Exception:
                    logger.exception("Could not persist surface history for run %s", run_id)
            if is_live_target_run and reports_path.is_file():
                try:
                    reports = json.loads(reports_path.read_text(encoding="utf-8"))
                    if isinstance(reports, list):
                        self.store.record_bug_reports(run_id, reports)
                except Exception:
                    logger.exception("Could not persist bug history for run %s", run_id)
        except RunCancelled:
            logger.info("Run %s stopped by user", run_id)
            RunArtifactLayout(self.store.runs_root, run_id).append_event(RunEvent(
                id=uuid4().hex, run_id=run_id, agent="api", correlation_id=run_id,
                # RunEventType has no cancelled type; the run's status says how it ended.
                type="error", payload={"code": "run_cancelled", "message": "Run stopped by user"},
            ))
            self.store.update(run_id, status="cancelled", error="Stopped by user")
        except Exception as exc:
            logger.exception("Run %s failed", run_id)
            layout = RunArtifactLayout(self.store.runs_root, run_id)
            layout.append_event(
                RunEvent(
                    id=uuid4().hex,
                    run_id=run_id,
                    agent="api",
                    correlation_id=run_id,
                    type="error",
                    payload={"message": str(exc)},
                )
            )
            self.store.update(run_id, status="failed", error=str(exc))
        finally:
            clear_cancellation(run_id)
            release_run_guard(run_id)
            release_run_budget(run_id)
            release_run_credentials(run_id)
            self.screencasts[run_id].close()
            self._tasks.pop(run_id, None)


run_service = RunService(settings.artifact_dir)
visual_baselines = VisualBaselineStore(settings.artifact_dir)
_queue_worker: RunQueueWorker | None = None
_outbox_worker: OutboxWorker | None = None
_jira_outbox_worker: OutboxWorker | None = None
_linear_outbox_worker: OutboxWorker | None = None
_verification_worker: VerificationQueueWorker | None = None
_schedule_task: asyncio.Task[None] | None = None


async def _schedule_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(run_service.store.enqueue_due_schedules)
        except Exception:
            logger.exception("Schedule dispatcher could not enqueue due runs")
        await asyncio.sleep(1.0)


@app.on_event("startup")
async def start_durable_workers() -> None:
    global _queue_worker, _outbox_worker, _jira_outbox_worker, _linear_outbox_worker
    global _verification_worker, _schedule_task
    validate_production_configuration(settings)
    _queue_worker = RunQueueWorker(
        run_service.store, run_service.execute_job,
        poll_interval_s=getattr(settings, "worker_poll_interval_s", 1.0),
        lease_seconds=getattr(settings, "worker_lease_seconds", 60),
    )
    _queue_worker.start()
    if getattr(settings, "slack_webhook_url", ""):
        from oculus.integrations.slack import SlackWebhookAdapter

        adapter = SlackWebhookAdapter(settings.slack_webhook_url)
        _outbox_worker = OutboxWorker(run_service.store, adapter.deliver)
        _outbox_worker.start()
    if bool(getattr(settings, "jira_enabled", False)):
        from oculus.integrations.jira import JiraCloudAdapter, build_jira_delivery

        adapter = JiraCloudAdapter(
            settings.jira_base_url, settings.jira_email, settings.jira_api_token,
            settings.jira_project_key, settings.jira_issue_type,
        )
        _jira_outbox_worker = OutboxWorker(
            run_service.store, build_jira_delivery(adapter, run_service.store, settings.jira_project_key),
            provider="jira",
        )
        _jira_outbox_worker.start()
    if bool(getattr(settings, "linear_enabled", False)):
        from oculus.integrations.linear import LinearCloudAdapter, build_linear_delivery

        adapter = LinearCloudAdapter(settings.linear_api_key, settings.linear_team_id)
        _linear_outbox_worker = OutboxWorker(
            run_service.store, build_linear_delivery(adapter, run_service.store, settings.linear_team_id),
            provider="linear",
        )
        _linear_outbox_worker.start()
    if getattr(settings, "jira_webhook_secret", "") or getattr(settings, "linear_webhook_secret", ""):
        _verification_worker = VerificationQueueWorker(
            run_service.store, run_service.execute_verification_job,
            poll_interval_s=getattr(settings, "worker_poll_interval_s", 1.0),
            lease_seconds=max(180, int(getattr(settings, "worker_lease_seconds", 60))),
        )
        _verification_worker.start()
    _schedule_task = asyncio.create_task(_schedule_loop(), name="oculus-schedule-dispatcher")


@app.on_event("shutdown")
async def stop_durable_workers() -> None:
    global _queue_worker, _outbox_worker, _jira_outbox_worker, _linear_outbox_worker
    global _verification_worker, _schedule_task
    if _schedule_task is not None:
        _schedule_task.cancel()
        try:
            await _schedule_task
        except asyncio.CancelledError:
            pass
        _schedule_task = None
    if _queue_worker is not None:
        await _queue_worker.close()
        _queue_worker = None
    if _outbox_worker is not None:
        await _outbox_worker.close()
        _outbox_worker = None
    if _jira_outbox_worker is not None:
        await _jira_outbox_worker.close()
        _jira_outbox_worker = None
    if _linear_outbox_worker is not None:
        await _linear_outbox_worker.close()
        _linear_outbox_worker = None
    if _verification_worker is not None:
        await _verification_worker.close()
        _verification_worker = None


def _public_run(row: dict[str, Any]) -> dict[str, Any]:
    from oculus.recorded.runs import recorded_marker

    run_id = row["run_id"]
    return {
        # Set when the run's model answers came from a recording.
        "recorded": recorded_marker(run_service.store.runs_root / run_id),
        "run_id": run_id,
        "target_url": row["target_url"],
        "application_id": row.get("application_id"),
        "mode": row.get("mode", "real"),
        "scan_mode": row.get("scan_mode", "full"),
        "spec": row["spec"],
        "status": row["status"],
        "error": row["error"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "events_url": f"/runs/{run_id}/events",
        "screencast_url": f"/runs/{run_id}/screencast",
        "detail_url": f"/runs/{run_id}",
        "artifacts_url": f"/runs/{run_id}/artifacts",
    }


def _read_comparison_state(run_id: str) -> tuple[dict[str, Any], list[str]]:
    root = run_service.store.runs_root.resolve()
    run_dir = (root / run_id).resolve()
    if run_dir.parent != root:
        return {}, ["state_path_invalid"]
    state_path = run_dir / "state.json"
    try:
        resolved_state = state_path.resolve()
        if resolved_state.parent != run_dir:
            return {}, ["state_path_invalid"]
        if resolved_state.stat().st_size > 4_000_000:
            return {}, ["state_summary_oversized"]
        state = json.loads(resolved_state.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, ["state_summary_missing"]
    except (OSError, json.JSONDecodeError):
        return {}, ["state_summary_invalid"]
    if not isinstance(state, dict):
        return {}, ["state_summary_invalid"]
    return state, []


def _comparison_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _comparison_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _comparison_run_metrics(row: dict[str, Any], state: dict[str, Any], state_unknowns: list[str]) -> dict[str, Any]:
    metrics = state.get("metrics") if isinstance(state.get("metrics"), dict) else {}
    raw_cases = state.get("test_cases")
    cases_valid = isinstance(raw_cases, list) and all(
        isinstance(case, dict) and isinstance(case.get("id"), str) and bool(case["id"])
        for case in raw_cases
    ) and len({case["id"] for case in raw_cases}) == len(raw_cases)
    cases = raw_cases if cases_valid else None
    raw_results = state.get("test_results")
    valid_verdicts = {"PASS", "FAIL", "INCONCLUSIVE"}
    results_valid = isinstance(raw_results, list) and all(
        isinstance(result, dict) and isinstance(result.get("test_id"), str) and bool(result["test_id"])
        and str(result.get("verdict", "")).upper() in valid_verdicts
        for result in raw_results
    ) and len({result["test_id"] for result in raw_results}) == len(raw_results)
    results = raw_results if results_valid else None
    analysis = state.get("incremental_analysis") if isinstance(state.get("incremental_analysis"), dict) else {}
    verdicts = {"PASS": 0, "FAIL": 0, "INCONCLUSIVE": 0}
    if results is not None:
        for result in results:
            verdicts[str(result["verdict"]).upper()] += 1
    is_full = row.get("scan_mode") == "full"
    unknowns = list(state_unknowns)
    if not cases_valid:
        unknowns.append("test_case_data_invalid" if isinstance(raw_cases, list) else "test_case_count_unknown")
    if not results_valid:
        unknowns.append("test_outcome_data_invalid" if isinstance(raw_results, list) else "test_outcomes_unknown")

    total_count = len(cases) if cases is not None else None
    selected_count = _comparison_count(analysis.get("selected_count"))
    skipped_count = _comparison_count(analysis.get("skipped_count"))
    if is_full and total_count is not None:
        if "selected_count" not in analysis:
            selected_count = total_count
        if "skipped_count" not in analysis:
            skipped_count = 0
    selection_valid = selected_count is not None and skipped_count is not None
    if selection_valid and total_count is not None:
        selection_valid = selected_count + skipped_count == total_count
    if not selection_valid:
        selected_count = skipped_count = None
        unknowns.append("selection_counts_invalid_or_unknown")

    executed_count = len(results) if results is not None else None
    state_complete = state.get("complete") if isinstance(state.get("complete"), bool) else None
    budget_exceeded = metrics.get("budget_exceeded") is True
    complete_for_comparison = state_complete is True and not budget_exceeded
    if state_complete is None:
        unknowns.append("run_completion_unknown")
    elif not complete_for_comparison:
        unknowns.append("run_incomplete_or_budget_limited")
    count_data_valid = cases_valid and results_valid and selection_valid
    if executed_count is not None:
        if total_count is not None and executed_count > total_count:
            count_data_valid = False
        if selected_count is not None and executed_count > selected_count:
            count_data_valid = False
        if complete_for_comparison and selected_count is not None and executed_count != selected_count:
            count_data_valid = False
        if not count_data_valid:
            executed_count = None
            unknowns.append("executed_case_count_inconsistent")

    if results is None:
        executed_count = None
    metric_fields = {
        "duration_seconds": "run_seconds",
        "llm_calls": "llm_calls",
        "tokens_used": "tokens_used",
        "estimated_cost_usd": "estimated_cost_usd",
    }
    values = {key: _comparison_number(metrics.get(source)) for key, source in metric_fields.items()}
    for key, value in values.items():
        if value is None:
            unknowns.append(f"{key}_unknown")
    raw_findings = state.get("findings") if isinstance(state.get("findings"), list) else None
    raw_bug_reports = state.get("bugs_found")
    bug_reports_valid = isinstance(raw_bug_reports, list) and all(
        isinstance(report, dict) and isinstance(report.get("id"), str) and bool(report["id"])
        for report in raw_bug_reports
    )
    persisted_occurrences = run_service.store.list_run_bug_occurrences(row["run_id"])
    persisted_report_ids = {item["report_id"] for item in persisted_occurrences}
    state_report_ids = {str(report["id"]) for report in raw_bug_reports} if bug_reports_valid else set()
    detection_evidence_complete = (
        bug_reports_valid
        and len(state_report_ids) == len(raw_bug_reports)
        and len(persisted_report_ids) == len(persisted_occurrences)
        and state_report_ids == persisted_report_ids
    )
    if not detection_evidence_complete:
        unknowns.append("detection_evidence_incomplete")
    if state.get("complete") is not True:
        complete_for_comparison = False
    surface_changes = analysis.get("surface_changes") if isinstance(analysis.get("surface_changes"), dict) else {}
    unknown_surfaces = surface_changes.get("unknown")
    if not isinstance(unknown_surfaces, list):
        unknown_surfaces = analysis.get("uncaptured_surfaces")
    if not isinstance(unknown_surfaces, list):
        unknown_surfaces = None
    if unknown_surfaces is None:
        unknowns.append("unknown_surfaces_unknown")
    if not isinstance(analysis.get("fallback_reasons"), list):
        unknowns.append("selection_fallback_reasons_unknown")
    if not isinstance(metrics.get("test_plan_reused"), bool):
        unknowns.append("plan_cache_reuse_unknown")
    return {
        "run_id": row["run_id"],
        "status": row.get("status"),
        "scan_mode": row.get("scan_mode"),
        "deployment_id": row.get("deployment_id"),
        "run_complete": state_complete,
        "budget_limited": budget_exceeded,
        "complete_for_comparison": complete_for_comparison,
        "count_data_valid": count_data_valid,
        "total_case_count": total_count,
        "selected_case_count": selected_count,
        "skipped_case_count": skipped_count,
        "executed_case_count": executed_count,
        "outcomes": verdicts if results is not None else None,
        "raw_finding_count": len(raw_findings) if raw_findings is not None else None,
        "detection_evidence_complete": detection_evidence_complete,
        "detected_bug_ids": sorted({item["bug_id"] for item in persisted_occurrences})
        if detection_evidence_complete else None,
        **values,
        "cache": {
            "plan_reused": metrics.get("test_plan_reused")
            if isinstance(metrics.get("test_plan_reused"), bool) else None,
            "candidate_source": metrics.get("test_plan_candidate_source")
            if isinstance(metrics.get("test_plan_candidate_source"), str) else None,
            "source_run_id": metrics.get("test_plan_source_run_id")
            if isinstance(metrics.get("test_plan_source_run_id"), str) else None,
        },
        "selection": {
            "execution_mode": analysis.get("execution_mode"),
            "fallback_reasons": analysis.get("fallback_reasons")
            if isinstance(analysis.get("fallback_reasons"), list) else None,
            "unknown_surfaces": unknown_surfaces,
        },
        "unknown_metrics": list(dict.fromkeys(unknowns)),
    }


def _artifact_urls(run_id: str) -> list[dict[str, str]]:
    run_dir = (run_service.store.runs_root / run_id).resolve()
    if not run_dir.is_dir():
        return []
    urls = []
    for path in sorted(run_dir.rglob("*")):
        if path.is_file():
            relative = path.relative_to(run_dir).as_posix()
            urls.append(
                {
                    "path": relative,
                    "url": f"/runs/{run_id}/artifacts/{quote(relative, safe='/')}",
                }
            )
    return urls


async def _validate_target(request: CreateRunRequest) -> str:
    """Authorize a target URL and resolve DNS off the API event loop."""
    policy = TargetPolicy(
        allowed_domains=getattr(settings, "allowed_domains", ()),
        allow_private_targets=getattr(settings, "allow_private_targets", False),
    )
    try:
        return await asyncio.to_thread(policy.validate_url, str(request.url))
    except TargetPolicyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "oculus-agent"}


@app.get("/ready")
async def readiness() -> dict[str, str]:
    """Report ready only when the configured relational database and artifact volume respond."""
    if not run_service.store.artifact_root.is_dir():
        raise HTTPException(status_code=503, detail="Artifact storage is unavailable")
    try:
        with run_service.store.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("Oculus database readiness check failed: %s", exc)
        raise HTTPException(status_code=503, detail="Database is unavailable") from exc
    return {"status": "ready", "database": "ok", "artifact_storage": "ok"}


@app.post("/visual-baselines", status_code=201, dependencies=[Depends(require_api_token)])
async def create_visual_baseline(request: VisualBaselineCreateRequest) -> dict[str, Any]:
    """Create an immutable PNG baseline for one exact app/deployment/profile state."""
    try:
        return visual_baselines.create(request.identity, request.screenshot_png_base64)
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except VisualBaselineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.delete("/visual-baselines/{baseline_id}", status_code=204, dependencies=[Depends(require_api_token)])
async def delete_visual_baseline(baseline_id: str) -> Response:
    if not visual_baselines.delete_baseline(baseline_id):
        raise HTTPException(status_code=404, detail="visual baseline not found")
    return Response(status_code=204)


@app.post("/visual-baselines/compare", dependencies=[Depends(require_api_token)])
async def compare_visual_baseline(request: VisualCompareRequest) -> dict[str, Any]:
    """Compare a candidate image. DIFF is evidence only and never creates a finding."""
    try:
        return visual_baselines.compare(
            request.identity, request.screenshot_png_base64, threshold=request.threshold,
        )
    except VisualBaselineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/visual-inspections", dependencies=[Depends(require_api_token)])
async def inspect_visual_surface(request: VisualInspectionRequest) -> dict[str, Any]:
    """Opt-in single-call visual interpretation for surfaces DOM inspection cannot cover."""
    if not getattr(settings, "visual_inspection_enabled", False):
        raise HTTPException(status_code=404, detail="Visual inspection is disabled")
    try:
        configured = ModelSettings.from_env()
        route = configured.routes["vlm"]
        if not route.configured:
            raise HTTPException(status_code=503, detail="The optional VLM route is not configured")
        bounded = replace(
            configured,
            mode="live",
            max_calls_per_run=1,
            max_tokens_per_run=4096,
            max_tokens_per_call=512,
            request_timeout_seconds=min(20.0, configured.request_timeout_seconds),
        )
        service = VisualInspectionService(ModelGateway(bounded), provider=route.provider, model=route.model)
        hypothesis = await service.inspect(
            run_id=f"visual-{uuid4().hex}", identity=request.identity, surface=request.surface,
            screenshot_png_base64=request.screenshot_png_base64,
            expected_behavior=request.expected_behavior,
        )
        return hypothesis.model_dump(mode="json")
    except VisualBaselineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HTTPException:
        raise
    except (RuntimeError, ValueError, TimeoutError) as exc:
        logger.warning("Optional visual inspection failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Optional visual inspection failed") from exc


@app.get("/visual-candidates/{candidate_id}/diff", dependencies=[Depends(require_api_token)])
async def get_visual_candidate_diff(candidate_id: str) -> FileResponse:
    path = visual_baselines.diff_path(candidate_id)
    if path is None:
        raise HTTPException(status_code=404, detail="visual comparison artifact not found")
    return FileResponse(path, media_type="image/png", filename=f"visual-diff-{candidate_id}.png")


@app.delete("/visual-candidates/{candidate_id}/diff", status_code=204,
            dependencies=[Depends(require_api_token)])
async def delete_visual_candidate_diff(candidate_id: str) -> Response:
    if not visual_baselines.delete_diff(candidate_id):
        raise HTTPException(status_code=404, detail="visual comparison artifact not found")
    return Response(status_code=204)


@app.get("/v1/models")
async def list_models() -> dict[str, Any]:
    return {"object": "list", "data": configured_model_specs()}


@app.post("/applications", status_code=201, dependencies=[Depends(require_api_token)])
async def create_application(request: CreateApplicationRequest) -> dict[str, Any]:
    run_request = CreateRunRequest(url=request.url, spec=request.spec)
    target_url = await _validate_target(run_request)
    try:
        return run_service.store.create_application(
            request.name, target_url, request.spec,
            environment=request.environment, critical_paths=request.critical_paths,
        )
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Application could not be registered") from exc


@app.get("/applications", dependencies=[Depends(require_api_token)])
async def list_applications(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    items, total = run_service.store.list_applications(limit=limit, offset=offset)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get("/applications/{application_id}", dependencies=[Depends(require_api_token)])
async def get_application(application_id: str) -> dict[str, Any]:
    item = run_service.store.get_application(application_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return item


@app.patch("/applications/{application_id}", dependencies=[Depends(require_api_token)])
async def update_application(
    application_id: str, request: UpdateApplicationRequest,
) -> dict[str, Any]:
    changes = request.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="At least one application field is required")
    if changes.get("url") is not None:
        target_request = CreateRunRequest(url=changes["url"], spec="application target validation")
        changes["url"] = await _validate_target(target_request)
    try:
        item = run_service.store.update_application(application_id, changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Application not found")
    cache.delete_application(application_id)
    return item


@app.post("/applications/{application_id}/deployments", status_code=201,
          dependencies=[Depends(require_api_token)])
async def create_deployment(
    application_id: str, request: DeploymentCreateRequest,
) -> dict[str, Any]:
    if run_service.store.get_application(application_id) is None:
        raise HTTPException(status_code=404, detail="Application not found")
    target_request = CreateRunRequest(url=request.target_url, spec="deployment target validation")
    target_url = await _validate_target(target_request)
    try:
        deployment = run_service.store.record_deployment(
            application_id,
            deployment_key=request.deployment_key,
            target_url=target_url,
            environment=request.environment,
            source_revision=request.source_revision,
        )
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Deployment key already exists") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if deployment is None:
        raise HTTPException(status_code=404, detail="Application not found")
    cache.delete_application(application_id)
    return deployment


def _test_plan_metadata(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": snapshot["run_id"],
        "application_id": snapshot["application_id"],
        "deployment_id": snapshot["deployment_id"],
        "application_revision": snapshot["application_revision"],
        "spec_fingerprint": snapshot["spec_fingerprint"],
        "surface_fingerprint": snapshot["surface_fingerprint"],
        "surface_complete": snapshot["surface_complete"],
        "plan_schema_version": snapshot["plan_schema_version"],
        "dependencies_complete": snapshot["dependencies_complete"],
        "case_count": len(snapshot["test_cases"]),
        "created_at": snapshot["created_at"],
    }


@app.get("/applications/{application_id}/test-plans", dependencies=[Depends(require_api_token)])
async def list_test_plans(
    application_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    if run_service.store.get_application(application_id) is None:
        raise HTTPException(status_code=404, detail="Application not found")
    items, total = run_service.store.list_test_plans(application_id, limit=limit, offset=offset)
    return {"items": [_test_plan_metadata(item) for item in items], "total": total,
            "limit": limit, "offset": offset}


@app.get("/applications/{application_id}/test-plans/latest", dependencies=[Depends(require_api_token)])
async def latest_test_plan(application_id: str) -> dict[str, Any]:
    if run_service.store.get_application(application_id) is None:
        raise HTTPException(status_code=404, detail="Application not found")
    items, _total = run_service.store.list_test_plans(application_id, limit=1)
    if not items:
        raise HTTPException(status_code=404, detail="Test plan not found")
    return _test_plan_metadata(items[0])


async def _start_deployment_run(application_id: str, deployment: dict[str, Any]) -> dict[str, str]:
    application = run_service.store.get_application(application_id)
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    request = CreateRunRequest(
        url=deployment["target_url"], spec=application["spec"], application_id=application_id,
    )
    target_url = await _validate_target(request)
    request = CreateRunRequest.model_validate({**request.model_dump(), "url": target_url})
    return run_service.start(
        request, "real", trigger_key=f"deployment:{deployment['id']}",
        deployment_id_override=deployment["id"],
    )


def _target_within_application(application: dict[str, Any], target_url: str, deployments: list[dict[str, Any]]) -> bool:
    target = urlsplit(target_url)
    candidates = [application["url"], *(item["target_url"] for item in deployments)]
    for candidate in candidates:
        base = urlsplit(str(candidate))
        if run_service.store._canonical_url(str(candidate)) == run_service.store._canonical_url(target_url):
            return True
        base_path = base.path.rstrip("/")
        if (
            base.scheme == target.scheme
            and base.netloc.lower() == target.netloc.lower()
            and (target.path == base_path or target.path.startswith(base_path + "/"))
        ):
            return True
    return False


@app.get("/applications/{application_id}/deployments", dependencies=[Depends(require_api_token)])
async def list_deployments(application_id: str) -> dict[str, Any]:
    if run_service.store.get_application(application_id) is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return {"items": run_service.store.list_deployments(application_id)}


@app.post("/applications/{application_id}/deployments/{deployment_id}/runs", status_code=202,
          dependencies=[Depends(require_api_token)])
async def trigger_deployment_run(application_id: str, deployment_id: str) -> dict[str, str]:
    deployment = next((
        item for item in run_service.store.list_deployments(application_id)
        if item["id"] == deployment_id
    ), None)
    if deployment is None:
        raise HTTPException(status_code=404, detail="Deployment not found")
    return await _start_deployment_run(application_id, deployment)


@app.post("/webhooks/deployments", status_code=202)
async def deployment_webhook(request: Request) -> dict[str, str]:
    """Accept a signed deployment event and enqueue its idempotent QA run."""
    secret = str(getattr(settings, "deployment_webhook_secret", "")).strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Deployment webhook is not configured")

    body_limit = 32 * 1024
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > body_limit:
                raise HTTPException(status_code=413, detail="Webhook body exceeds 32 KiB")
        except ValueError:
            pass
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > body_limit:
            raise HTTPException(status_code=413, detail="Webhook body exceeds 32 KiB")

    from oculus.webhooks import verify_deployment_signature

    if not verify_deployment_signature(
        secret,
        request.headers.get("x-oculus-timestamp"),
        request.headers.get("x-oculus-signature"),
        bytes(body),
        max_skew_seconds=int(getattr(settings, "deployment_webhook_skew_seconds", 300)),
    ):
        raise HTTPException(status_code=401, detail="Invalid deployment webhook signature")
    try:
        payload = DeploymentWebhookRequest.model_validate_json(bytes(body))
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail="Invalid deployment webhook payload") from exc

    application = run_service.store.get_application(payload.application_id)
    if application is None:
        raise HTTPException(status_code=404, detail="Application not found")
    target_request = CreateRunRequest(url=payload.target_url, spec="deployment webhook target validation")
    target_url = await _validate_target(target_request)
    if not _target_within_application(
        application, target_url, run_service.store.list_deployments(payload.application_id),
    ):
        raise HTTPException(status_code=400, detail="Deployment target is outside the application's registered scope")
    try:
        deployment = run_service.store.record_deployment(
            payload.application_id,
            deployment_key=payload.deployment_key,
            target_url=target_url,
            environment=payload.environment,
            source_revision=payload.source_revision,
        )
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Deployment key already exists") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if deployment is None:
        raise HTTPException(status_code=404, detail="Application not found")
    cache.delete_application(payload.application_id)
    return await _start_deployment_run(payload.application_id, deployment)


async def _read_bounded_webhook_body(request: Request, *, maximum: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            parsed_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Webhook content length is invalid") from exc
        if parsed_length < 0:
            raise HTTPException(status_code=400, detail="Webhook content length is invalid")
        if parsed_length > maximum:
            raise HTTPException(status_code=413, detail="Webhook body is too large")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > maximum:
            raise HTTPException(status_code=413, detail="Webhook body is too large")
    return bytes(body)


@app.post("/webhooks/jira/issues", status_code=202)
async def jira_issue_webhook(request: Request) -> dict[str, Any]:
    """Queue evidence-based verification when a mapped Jira issue becomes resolved."""
    secret = str(getattr(settings, "jira_webhook_secret", "")).strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Jira issue webhook is not configured")
    body = await _read_bounded_webhook_body(request, maximum=128 * 1024)
    if not verify_jira_webhook(secret, request.headers.get("x-hub-signature"), body):
        raise HTTPException(status_code=401, detail="Invalid Jira webhook signature")
    try:
        event = parse_jira_resolution_event(body)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Jira webhook timestamp is invalid or stale") from exc
    if event is None:
        return {"accepted": True, "status": "ignored"}
    try:
        result = await asyncio.to_thread(
            run_service.store.enqueue_issue_resolution_verification,
            "jira", event["delivery_id"], event["external_issue_id"], hashlib.sha256(body).hexdigest(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="Jira webhook delivery identity conflicts with prior delivery") from exc
    return result


@app.post("/webhooks/linear/issues", status_code=202)
async def linear_issue_webhook(request: Request) -> dict[str, Any]:
    """Queue evidence-based verification when a mapped Linear issue becomes resolved."""
    secret = str(getattr(settings, "linear_webhook_secret", "")).strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Linear issue webhook is not configured")
    body = await _read_bounded_webhook_body(request, maximum=128 * 1024)
    delivery_id = request.headers.get("linear-delivery")
    if not verify_linear_webhook(secret, request.headers.get("linear-signature"), body):
        raise HTTPException(status_code=401, detail="Invalid Linear webhook signature")
    try:
        event = parse_linear_resolution_event(body, delivery_id)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Linear webhook timestamp is invalid or stale") from exc
    if event is None:
        return {"accepted": True, "status": "ignored"}
    try:
        result = await asyncio.to_thread(
            run_service.store.enqueue_issue_resolution_verification,
            "linear", event["delivery_id"], event["external_issue_id"], hashlib.sha256(body).hexdigest(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="Linear webhook delivery identity conflicts with prior delivery") from exc
    return result


@app.post("/schedules", status_code=201, dependencies=[Depends(require_api_token)])
async def create_schedule(request: ScheduleCreateRequest) -> dict[str, Any]:
    schedule = run_service.store.create_schedule(
        request.application_id, request.interval_seconds, request.timezone,
    )
    if schedule is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return schedule


@app.get("/schedules", dependencies=[Depends(require_api_token)])
async def list_schedules(application_id: str | None = None) -> dict[str, Any]:
    return {"items": run_service.store.list_schedules(application_id)}


@app.patch("/schedules/{schedule_id}", dependencies=[Depends(require_api_token)])
async def update_schedule(schedule_id: str, request: ScheduleUpdateRequest) -> dict[str, Any]:
    try:
        schedule = run_service.store.update_schedule(schedule_id, **request.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return schedule


@app.delete("/schedules/{schedule_id}", status_code=204,
            dependencies=[Depends(require_api_token)])
async def delete_schedule(schedule_id: str) -> Response:
    if not run_service.store.delete_schedule(schedule_id):
        raise HTTPException(status_code=404, detail="Schedule not found")
    return Response(status_code=204)


@app.get("/integrations/slack", dependencies=[Depends(require_api_token)])
async def slack_integration_status() -> dict[str, Any]:
    """Report delivery health without exposing the configured webhook secret."""
    return {
        "provider": "slack",
        "enabled": bool(getattr(settings, "slack_webhook_url", "")),
        "counts": run_service.store.outbox_counts(),
        "recent": run_service.store.list_outbox(limit=20),
    }


@app.get("/integrations/jira", dependencies=[Depends(require_api_token)])
async def jira_integration_status() -> dict[str, Any]:
    """Report Jira delivery health without exposing credentials."""
    return {
        "provider": "jira",
        "enabled": bool(getattr(settings, "jira_enabled", False)),
        "counts": run_service.store.outbox_counts(provider="jira"),
        "recent": run_service.store.list_outbox(limit=20, provider="jira"),
        "mappings": run_service.store.list_jira_mappings(limit=50),
    }


@app.get("/integrations/linear", dependencies=[Depends(require_api_token)])
async def linear_integration_status() -> dict[str, Any]:
    return {
        "provider": "linear",
        "enabled": bool(getattr(settings, "linear_enabled", False)),
        "counts": run_service.store.outbox_counts(provider="linear"),
        "recent": run_service.store.list_outbox(limit=20, provider="linear"),
        "mappings": run_service.store.list_jira_mappings(limit=50, provider="linear"),
    }


@app.post("/integrations/{provider}/outbox/{outbox_id}/retry", status_code=202,
          dependencies=[Depends(require_api_token)])
async def retry_integration_delivery(provider: str, outbox_id: str) -> dict[str, Any]:
    enabled = {
        "slack": bool(getattr(settings, "slack_webhook_url", "")),
        "jira": bool(getattr(settings, "jira_enabled", False)),
        "linear": bool(getattr(settings, "linear_enabled", False)),
    }
    if provider not in enabled:
        raise HTTPException(status_code=404, detail="Integration provider not found")
    if not enabled[provider]:
        raise HTTPException(status_code=409, detail="Integration provider is not enabled")
    try:
        result = await asyncio.to_thread(run_service.store.retry_outbox_job, provider, outbox_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Integration delivery not found")
    return result


@app.get("/bugs", dependencies=[Depends(require_api_token)])
async def list_bugs(
    application_id: str | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    items, total = run_service.store.list_bugs(
        application_id=application_id, status=status, limit=limit, offset=offset,
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get("/bugs/{bug_id}", dependencies=[Depends(require_api_token)])
async def get_bug(bug_id: str) -> dict[str, Any]:
    item = run_service.store.get_bug(bug_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Bug not found")
    return item


@app.patch("/bugs/{bug_id}/status", dependencies=[Depends(require_api_token)])
async def update_bug_status(bug_id: str, status: str = Body(embed=True)) -> dict[str, Any]:
    try:
        item = run_service.store.set_bug_status(bug_id, status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Bug not found")
    return item


def _redact_verification_output(value: str) -> str:
    return re.sub(
        r"(?i)(authorization\s*[:=]\s*bearer\s+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s,;]+",
        r"\1[REDACTED]", value[-12000:],
    )


@app.post("/bugs/{bug_id}/verify", dependencies=[Depends(require_api_token)])
async def verify_bug_fix(bug_id: str, request: VerifyBugRequest) -> dict[str, Any]:
    bug = run_service.store.get_bug(bug_id)
    if bug is None:
        raise HTTPException(status_code=404, detail="Bug not found")
    deployment = next((
        item for item in run_service.store.list_deployments(bug["application_id"])
        if item["id"] == request.deployment_id
    ), None)
    if deployment is None:
        raise HTTPException(status_code=404, detail="Deployment not found for this application")
    target_request = CreateRunRequest(url=deployment["target_url"], spec="Bug fix verification")
    target_url = await _validate_target(target_request)

    from oculus.reporter.repro import (
        VerifyResult,
        VerifyStatus,
        find_repro,
        verify_repro,
    )

    source_run_id = request.run_id
    repro_path = None
    occurrences = bug["occurrences"]
    candidate_runs = [source_run_id] if source_run_id else [item["run_id"] for item in reversed(occurrences)]
    for candidate in candidate_runs:
        try:
            repro_path = find_repro(
                bug_id, run_dir=run_service.store.runs_root / candidate,
            )
            source_run_id = candidate
            break
        except (FileNotFoundError, ValueError):
            if request.run_id:
                break
    try:
        attempt = run_service.store.begin_bug_verification(
            bug_id, deployment_id=deployment["id"], run_id=source_run_id,
            repro_path=str(repro_path) if repro_path else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if attempt is None:
        raise HTTPException(status_code=404, detail="Bug not found")

    run_dir = run_service.store.runs_root / source_run_id if source_run_id and repro_path else None
    try:
        result = await asyncio.to_thread(
            verify_repro,
            bug_id,
            target_url,
            run_dir=run_dir,
            runs_root=run_service.store.runs_root,
            timeout_s=request.timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - infrastructure problems are recorded, never treated as FAIL
        result = VerifyResult(
            bug_id=bug_id, status=VerifyStatus.ERROR, base_url=target_url,
            repro_path=repro_path, error=f"Verification could not run ({type(exc).__name__})",
        )
    outcome = result.status.value
    output = _redact_verification_output(result.output_tail or result.error or "")
    completed = run_service.store.complete_bug_verification(
        attempt["id"], status=outcome, output_tail=output,
        repro_path=str(result.repro_path) if result.repro_path else None,
    )
    if completed is None:
        raise HTTPException(status_code=409, detail="Verification attempt could not be completed")
    return completed


@app.post("/runs", status_code=202, dependencies=[Depends(require_api_token)])
async def create_run(
    request: CreateRunRequest,
    mode: Literal["real", "fixture"] = Query(
        default="real",
        description="Run the browser pipeline or the offline golden-fixture pipeline",
    ),
) -> dict[str, str]:
    target_url = await _validate_target(request)
    request = CreateRunRequest.model_validate({**request.model_dump(), "url": target_url})
    if request.scan_mode == "incremental" and mode != "real":
        raise HTTPException(status_code=400, detail="Incremental scans require the live browser pipeline")
    return run_service.start(request, mode)


@app.get("/replays", dependencies=[Depends(require_api_token)])
async def list_recorded_runs() -> dict[str, Any]:
    """The apps with recorded model answers, and whether each can be played now."""
    from oculus.recorded.runs import list_recordings

    return {"items": await asyncio.to_thread(list_recordings)}


@app.post("/replays/{name}/runs", status_code=202, dependencies=[Depends(require_api_token)])
async def play_recorded_run(name: str) -> dict[str, str]:
    """Start a full run on one of our apps with recorded model answers: no keys, no internet."""
    from oculus.recorded.runs import RecordedRunError, get_app, load_tape, start_problem

    try:
        target, tape = get_app(name), load_tape(name)
    except RecordedRunError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    problem = await asyncio.to_thread(start_problem, target, tape.header)
    if problem:
        raise HTTPException(status_code=409, detail=f"{problem} Start it with: {target.start_command}")
    started = run_service.start(CreateRunRequest(url=target.url, spec=target.spec), "real", name)
    return {**started, "target_url": target.url, "spec": target.spec}


@app.get("/runs", dependencies=[Depends(require_api_token)])
async def list_runs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    application_id: str | None = Query(default=None, min_length=1, max_length=128),
) -> dict[str, Any]:
    if application_id and run_service.store.get_application(application_id) is None:
        raise HTTPException(status_code=404, detail="Application not found")
    items, total = run_service.store.list(limit=limit, offset=offset, application_id=application_id)
    return {
        "items": [_public_run(item) for item in items],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@app.get("/applications/{application_id}/run-comparisons", dependencies=[Depends(require_api_token)])
async def compare_application_runs(
    application_id: str,
    full_run_id: str = Query(min_length=1, max_length=128),
    incremental_run_id: str = Query(min_length=1, max_length=128),
) -> dict[str, Any]:
    """Compare one completed full run with one completed incremental run."""
    if full_run_id == incremental_run_id:
        raise HTTPException(status_code=422, detail="Full and incremental run IDs must differ")
    if run_service.store.get_application(application_id) is None:
        raise HTTPException(status_code=404, detail="Application not found")
    full_row, incremental_row = run_service.store.get_run_comparison_pair(
        application_id, full_run_id, incremental_run_id,
    )
    if full_row is None or incremental_row is None:
        raise HTTPException(status_code=404, detail="One or both runs were not found for this application")
    for row, expected_mode, label in (
        (full_row, "full", "Full"), (incremental_row, "incremental", "Incremental"),
    ):
        if row.get("mode") != "real":
            raise HTTPException(status_code=422, detail=f"{label} comparison side must be a real run")
        if row.get("scan_mode") != expected_mode:
            raise HTTPException(status_code=422, detail=f"{label} run must use {expected_mode} scan mode")
        if row.get("status") != "completed":
            raise HTTPException(status_code=409, detail=f"{label} run is not completed")

    full_state, full_state_unknowns = _read_comparison_state(full_run_id)
    incremental_state, incremental_state_unknowns = _read_comparison_state(incremental_run_id)
    full = _comparison_run_metrics(full_row, full_state, full_state_unknowns)
    incremental = _comparison_run_metrics(incremental_row, incremental_state, incremental_state_unknowns)
    full_bug_ids = full["detected_bug_ids"]
    incremental_bug_ids = incremental["detected_bug_ids"]
    detection_known = bool(
        full["complete_for_comparison"] and incremental["complete_for_comparison"]
        and full["detection_evidence_complete"] and incremental["detection_evidence_complete"]
        and full_bug_ids is not None and incremental_bug_ids is not None
    )
    missed_bug_ids = sorted(set(full_bug_ids) - set(incremental_bug_ids)) if detection_known else None
    detection_parity = not missed_bug_ids if missed_bug_ids is not None else None
    detection_recall = (
        1.0 if not full_bug_ids else len(set(full_bug_ids) & set(incremental_bug_ids)) / len(full_bug_ids)
    ) if detection_known else None
    full_executed = full["executed_case_count"]
    incremental_executed = incremental["executed_case_count"]
    observed_savings = (
        1.0 - incremental_executed / full_executed
        if (
            full["count_data_valid"] and incremental["count_data_valid"]
            and isinstance(full_executed, int) and full_executed > 0 and isinstance(incremental_executed, int)
        )
        else None
    )
    same_deployment = bool(
        full_row.get("deployment_id")
        and full_row.get("deployment_id") == incremental_row.get("deployment_id")
    )
    warning = []
    if not same_deployment:
        warning.append("deployment_identity_unknown_or_different")
    if detection_parity is False:
        warning.append("incremental_run_missed_full_run_bug_ids")
    if detection_parity is None:
        warning.append("detection_evidence_or_run_completeness_unknown")
    savings_eligible = bool(
        observed_savings is not None and detection_parity is True and same_deployment
        and full["complete_for_comparison"] and incremental["complete_for_comparison"]
    )

    def delta(metric: str) -> int | float | None:
        left, right = full.get(metric), incremental.get(metric)
        return right - left if isinstance(left, (int, float)) and isinstance(right, (int, float)) else None

    return {
        "application_id": application_id,
        "full": full,
        "incremental": incremental,
        "comparison": {
            "same_deployment": same_deployment,
            "detection_parity": detection_parity,
            "detection_recall_vs_full": detection_recall,
            "missed_bug_ids": missed_bug_ids,
            "observed_case_savings_fraction": observed_savings,
            "validated_case_savings_fraction": observed_savings if savings_eligible else None,
            "savings_claim_eligible": savings_eligible,
            "deltas_incremental_minus_full": {
                key: delta(key) for key in (
                    "executed_case_count", "duration_seconds", "llm_calls", "tokens_used", "estimated_cost_usd",
                )
            },
            "warnings": warning,
            "metric_caveats": ["LLM cost is an estimate and may reflect different model pricing or configuration."],
        },
    }


@app.get("/runs/{run_id}", dependencies=[Depends(require_api_token)])
async def get_run(run_id: str) -> dict[str, Any]:
    row = run_service.store.get(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    run_dir = run_service.store.runs_root / run_id
    state_path = run_dir / "state.json"
    try:
        summary = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        summary = None
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=500, detail="Run state is invalid JSON"
        ) from exc
    if summary is not None:
        from oculus.reporter.outcome import explain_summary

        explain_summary(summary, row["target_url"])
    return {**_public_run(row), "summary": summary, "artifacts": _artifact_urls(run_id)}


async def _refresh_reports(run_id: str) -> tuple[Path, dict[str, Any]]:
    """Re-write a finished run's exports and PDF from its saved state.

    Done on every download (about a second) so report wording and format improvements
    also apply to runs that finished earlier."""
    from oculus_contracts.models import BugReport, TestCase, TestResult

    from oculus.reporter.document import render_pdf
    from oculus.reporter.exporters import write_exports

    row = run_service.store.get(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    run_dir = run_service.store.runs_root / run_id
    reports_dir = run_dir / "reports"
    source = reports_dir / "bug_reports.json"
    if not source.is_file():
        raise HTTPException(status_code=409, detail="This run has not filed its reports yet")
    reports = [BugReport.model_validate(item) for item in json.loads(source.read_text(encoding="utf-8"))]
    try:
        state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    written = write_exports(
        reports, reports_dir, target_url=row["target_url"], run_id=run_id,
        results=[TestResult.model_validate(item) for item in state.get("test_results", [])],
        cases=[TestCase.model_validate(item) for item in state.get("test_cases", [])])
    await render_pdf(written["html"].read_text(encoding="utf-8"), reports_dir / "bug_report.pdf")
    return run_dir, row


@app.get("/runs/{run_id}/report.pdf", dependencies=[Depends(require_api_token)])
async def get_report_pdf(run_id: str) -> FileResponse:
    """Serve the run's bug report PDF, re-rendered so it uses the current layout."""
    run_dir, _ = await _refresh_reports(run_id)
    return FileResponse(run_dir / "reports" / "bug_report.pdf", media_type="application/pdf",
                        filename=f"omniagent-bug-report-{run_id[:8]}.pdf")


@app.get("/runs/{run_id}/bundle.zip", dependencies=[Depends(require_api_token)])
async def get_run_bundle(run_id: str) -> Response:
    """Everything from a run in one zip: the reports in every format and runnable tests."""
    from oculus.reporter.bundle import build_bundle

    run_dir, row = await _refresh_reports(run_id)
    data = build_bundle(run_dir, run_id=run_id, target_url=row["target_url"])
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="oculus-run-{run_id[:8]}.zip"'})


@app.get("/runs/{run_id}/reports", dependencies=[Depends(require_api_token)])
async def get_reports(run_id: str) -> dict[str, Any]:
    """The run's bug reports with their gate and Red Team results, for the report cards."""
    if run_service.store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Run not found")
    reports_dir = run_service.store.runs_root / run_id / "reports"
    if not (reports_dir / "bug_reports.json").is_file():
        raise HTTPException(status_code=409, detail="This run has not filed its reports yet")

    def load(name: str) -> list[Any]:
        path = reports_dir / name
        # Runs from before gates/verifications were persisted have only bug_reports.json.
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []

    return {"reports": load("bug_reports.json"), "gates": load("gate_results.json"),
            "verifications": load("verification_results.json")}


_REPLAY_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}\.json\.gz$")


@app.get("/runs/{run_id}/replays/{name}", dependencies=[Depends(require_api_token)])
async def get_replay(run_id: str, name: str) -> FileResponse:
    """One case's saved DOM replay (C-08), as gzipped JSON the browser decompresses itself."""
    if run_service.store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if not _REPLAY_NAME.fullmatch(name):
        raise HTTPException(status_code=400, detail="Invalid replay name")
    path = run_service.store.runs_root / run_id / "replays" / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="No replay for this case")
    return FileResponse(path, media_type="application/json", headers={"Content-Encoding": "gzip"})


@app.post("/runs/{run_id}/cancel", status_code=202, dependencies=[Depends(require_api_token)])
async def cancel_run(run_id: str) -> dict[str, str]:
    row = run_service.store.get(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if row["status"] not in {"queued", "running"}:
        return {"run_id": run_id, "status": row["status"]}
    if run_id not in run_service._tasks:
        if run_service.store.cancel_queued_job(run_id):
            return {"run_id": run_id, "status": "cancelled"}
        raise HTTPException(status_code=409, detail="Run is owned by a worker and cannot be cancelled through this API process")
    # Interrupts the current model call or browser work (see oculus.cancellation).
    cancel_run_flag(run_id)
    return {"run_id": run_id, "status": "cancelling"}


@app.delete("/runs/{run_id}", status_code=204, dependencies=[Depends(require_api_token)])
async def delete_run(run_id: str) -> Response:
    row = run_service.store.get(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    task = run_service._tasks.get(run_id)
    if row["status"] in {"queued", "running"} or (task is not None and not task.done()):
        raise HTTPException(status_code=409, detail="Cancel the run and wait for it to stop before deleting it")
    if not run_service.store.delete(run_id):
        raise HTTPException(status_code=409, detail="This run is retained because application history references its evidence")
    return Response(status_code=204)


@app.get("/runs/{run_id}/artifacts", dependencies=[Depends(require_api_token)])
async def list_artifacts(run_id: str) -> dict[str, Any]:
    if run_service.store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return {"run_id": run_id, "items": _artifact_urls(run_id)}


@app.get("/runs/{run_id}/events", dependencies=[Depends(require_api_token)])
async def stream_run_events(
    run_id: str,
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    if run_service.store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        resume_after = int(last_event_id) if last_event_id is not None else -1
        if resume_after < -1:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail="Last-Event-ID must be an integer"
        ) from exc

    async def events():
        last_sent = resume_after
        last_heartbeat = time.monotonic()
        events_path = run_service.store.runs_root / run_id / "events.ndjson"
        while not await request.is_disconnected():
            lines: list[str] = []
            try:
                with events_path.open(encoding="utf-8") as stream:
                    lines = stream.readlines()
            except FileNotFoundError:
                pass
            for sequence, line in enumerate(lines):
                if sequence <= last_sent or not line.endswith("\n"):
                    continue
                try:
                    event = RunEvent.model_validate_json(line)
                except ValueError:
                    logger.exception(
                        "Skipping invalid event in %s at sequence %s", run_id, sequence
                    )
                    last_sent = sequence
                    continue
                yield f"id: {sequence}\ndata: {event.model_dump_json()}\n\n"
                last_sent = sequence
            row = run_service.store.get(run_id)
            if (
                row
                and RunStore.is_terminal(row["status"])
                and last_sent >= len(lines) - 1
            ):
                break
            if time.monotonic() - last_heartbeat >= 10:
                yield ": keep-alive\n\n"
                last_heartbeat = time.monotonic()
            await asyncio.sleep(0.2)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@app.websocket("/runs/{run_id}/screencast")
async def stream_screencast(websocket: WebSocket, run_id: str) -> None:
    """Stream CDP frames and action overlays without modifying the target DOM."""
    if run_service.store.get(run_id) is None:
        await websocket.close(code=4404, reason="Run not found")
        return
    hub = run_service.screencasts.get(run_id)
    if hub is None:
        await websocket.close(code=4404, reason="Run has no live screencast")
        return

    await websocket.accept()
    try:
        auth_message = await asyncio.wait_for(websocket.receive_json(), timeout=5)
    except WebSocketDisconnect:
        # The UI may close/reconnect while a run is starting. The peer is
        # already gone, so don't turn that normal disconnect into an ASGI error.
        return
    except (TimeoutError, ValueError):
        try:
            await websocket.close(code=4401, reason="Screencast authentication handshake required")
        except WebSocketDisconnect:
            pass
        return
    expected = _configured_api_token()
    supplied = auth_message.get("token", "") if isinstance(auth_message, dict) else ""
    bearer_ok = isinstance(supplied, str) and _valid_bearer_token(f"Bearer {supplied}", expected)
    session_ok = validate_session_cookie(expected, websocket.cookies.get("oculus_session"), now=int(time.time()))
    origin = websocket.headers.get("origin", "")
    host = websocket.headers.get("host", "")
    same_origin = bool(origin and host and urlsplit(origin).netloc.lower() == host.lower())
    if (not isinstance(auth_message, dict) or auth_message.get("type") != "auth"
            or (expected and not (bearer_ok or (session_ok and same_origin)))):
        await websocket.close(code=4401, reason="Invalid screencast credentials")
        return

    async def receive_choices() -> None:
        """``{"type": "follow", "worker_id": 2}``: slow down that worker's tests instead."""
        while True:
            try:
                message = await websocket.receive_json()
            except WebSocketDisconnect:
                return
            except (KeyError, ValueError):
                continue  # not JSON text
            if isinstance(message, dict) and message.get("type") == "follow" and type(message.get("worker_id")) is int:
                hub.followed_worker = message["worker_id"]

    queue = hub.subscribe()
    choices = asyncio.create_task(receive_choices())
    try:
        await websocket.send_json({"kind": "ready", "run_id": run_id})
        while True:
            message = await queue.get()
            await websocket.send_json(message)
            if message.get("kind") == "closed":
                break
    except WebSocketDisconnect:
        pass
    finally:
        choices.cancel()
        hub.unsubscribe(queue)


@app.get(
    "/runs/{run_id}/artifacts/{artifact_path:path}",
    dependencies=[Depends(require_api_token)],
)
async def get_artifact(run_id: str, artifact_path: str) -> FileResponse:
    if run_service.store.get(run_id) is None:
        raise HTTPException(status_code=404, detail="Run not found")
    run_dir = (run_service.store.runs_root / run_id).resolve()
    candidate = (run_dir / artifact_path).resolve()
    if not candidate.is_relative_to(run_dir) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return FileResponse(candidate)
