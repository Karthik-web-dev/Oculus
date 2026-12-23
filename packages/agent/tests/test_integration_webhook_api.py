from __future__ import annotations

import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from uuid import uuid4

from oculus import api
from oculus.api import RunService
from oculus.persistence import integration_webhook_events, verification_jobs
from oculus.run_store import RunStore
from fastapi.testclient import TestClient
from sqlalchemy import select

REPORT = {
    "id": "checkout-total", "severity": "P1", "title": "Checkout total differs",
    "category": "functional", "oracle_id": "spec-assertion",
    "symptom_signature": "Checkout total is too high", "expected": "$10", "actual": "$12",
    "affected_paths": ["/checkout"],
}


def _configure_webhook_api(monkeypatch, tmp_path, **settings):
    values = {
        "artifact_dir": tmp_path, "allowed_domains": (), "allow_private_targets": True,
        "api_token": "api-test-token", "jira_webhook_secret": "jira-signing-secret",
        "linear_webhook_secret": "linear-signing-secret",
    }
    values.update(settings)
    monkeypatch.setattr(api, "settings", SimpleNamespace(**values))
    monkeypatch.setattr(api, "run_service", RunService(tmp_path))
    return api.run_service.store


def _linked_bug(store: RunStore, provider: str) -> str:
    application = store.create_application("Shop", "https://shop.example.test/", "Checkout QA")
    deployment = store.record_deployment(
        application["id"], deployment_key="deployment-1", target_url=application["url"],
        environment="staging",
    )
    run_id = f"webhook-run-{uuid4().hex}"
    store.create(run_id, application["url"], application["spec"],
                 application_id=application["id"], deployment_id=deployment["id"])
    store.update(run_id, status="completed")
    bug = store.record_bug_reports(run_id, [REPORT])[0]
    issue_number = uuid4().int % 1_000_000_000 + 1
    issue_id = str(issue_number) if provider == "jira" else str(uuid4())
    issue_key = f"OCULUS-{issue_number}" if provider == "jira" else f"ARG-{issue_number}"
    issue_url = (f"https://oculus.atlassian.net/browse/{issue_key}" if provider == "jira"
                 else f"https://linear.app/oculus/issue/{issue_key}/checkout-total")
    store.reserve_issue_mapping(provider, application["id"], bug["id"], "OCULUS")
    store.save_external_issue_mapping(provider, application["id"], bug["id"], {
        "id": issue_id, "key": issue_key, "browse_url": issue_url,
    })
    return issue_id


def _jira_event(issue_id: str, changelog_id: str) -> bytes:
    return json.dumps({
        "webhookEvent": "jira:issue_updated", "timestamp": int(time.time() * 1000),
        "issue": {"id": issue_id, "fields": {"status": {
            "name": "Done", "statusCategory": {"key": "done"},
        }}},
        "changelog": {"id": changelog_id, "items": [{
            "field": "status", "fromString": "Open", "toString": "Done",
        }]},
    }, separators=(",", ":")).encode()


def _linear_event(issue_id: str) -> tuple[bytes, str]:
    delivery_id = str(uuid4())
    body = json.dumps({
        "type": "Issue", "action": "update", "webhookTimestamp": int(time.time() * 1000),
        "updatedFrom": {"stateId": "old"},
        "data": {"id": issue_id, "state": {"id": "done", "type": "completed", "name": "Done"}},
    }, separators=(",", ":")).encode()
    return body, delivery_id


def test_jira_issue_webhook_signature_and_duplicate_are_durable(tmp_path, monkeypatch):
    store = _configure_webhook_api(monkeypatch, tmp_path)
    issue_id = _linked_bug(store, "jira")
    changelog_id = uuid4().hex
    body = _jira_event(issue_id, changelog_id)
    signature = "sha256=" + hmac.new(b"jira-signing-secret", body, hashlib.sha256).hexdigest()
    client = TestClient(api.app)

    assert client.post("/webhooks/jira/issues", content=body).status_code == 401
    accepted = client.post("/webhooks/jira/issues", content=body, headers={"X-Hub-Signature": signature})
    replay = client.post("/webhooks/jira/issues", content=body, headers={"X-Hub-Signature": signature})

    assert accepted.status_code == 202 and accepted.json()["status"] == "queued"
    assert replay.status_code == 202 and replay.json()["duplicate"] is True
    delivery_id = f"jira:{issue_id}:{changelog_id}"
    with store.engine.connect() as connection:
        jobs = connection.execute(select(verification_jobs).where(
            verification_jobs.c.provider == "jira", verification_jobs.c.delivery_id == delivery_id,
        )).mappings().all()
        events = connection.execute(select(integration_webhook_events).where(
            integration_webhook_events.c.provider == "jira", integration_webhook_events.c.delivery_id == delivery_id,
        )).mappings().all()
    assert len(jobs) == len(events) == 1


def test_linear_issue_webhook_requires_signature_and_accepts_one_delivery(tmp_path, monkeypatch):
    store = _configure_webhook_api(monkeypatch, tmp_path)
    issue_id = _linked_bug(store, "linear")
    body, delivery_id = _linear_event(issue_id)
    signature = hmac.new(b"linear-signing-secret", body, hashlib.sha256).hexdigest()
    headers = {"Linear-Delivery": delivery_id, "Linear-Signature": signature}
    client = TestClient(api.app)

    assert client.post("/webhooks/linear/issues", content=body,
                       headers={"Linear-Delivery": delivery_id}).status_code == 401
    response = client.post("/webhooks/linear/issues", content=body, headers=headers)

    assert response.status_code == 202
    assert response.json()["status"] == "queued"
    with store.engine.connect() as connection:
        jobs = connection.execute(select(verification_jobs).where(
            verification_jobs.c.provider == "linear", verification_jobs.c.delivery_id == delivery_id,
        )).mappings().all()
        events = connection.execute(select(integration_webhook_events).where(
            integration_webhook_events.c.provider == "linear", integration_webhook_events.c.delivery_id == delivery_id,
        )).mappings().all()
    assert len(jobs) == len(events) == 1


def test_issue_webhook_routes_reject_oversized_requests_and_missing_configuration(tmp_path, monkeypatch):
    _configure_webhook_api(monkeypatch, tmp_path, jira_webhook_secret="")
    client = TestClient(api.app)
    assert client.post("/webhooks/jira/issues", content=b"{}").status_code == 503

    _configure_webhook_api(monkeypatch, tmp_path)
    oversized = b" " * (128 * 1024 + 1)
    response = TestClient(api.app).post(
        "/webhooks/jira/issues", content=oversized, headers={"X-Hub-Signature": "sha256=" + "0" * 64},
    )
    assert response.status_code == 413


def test_manual_outbox_retry_is_authenticated_provider_scoped_and_failure_only(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/example")
    store = _configure_webhook_api(
        monkeypatch, tmp_path, api_token="api-test-token",
        slack_webhook_url="https://hooks.slack.com/services/T/B/example", jira_enabled=True,
    )
    application = store.create_application("Shop", "https://shop.example.test/", "Checkout QA")
    run_id = f"retry-run-{uuid4().hex}"
    store.create(run_id, application["url"], application["spec"], application_id=application["id"])
    store.update(run_id, status="completed")
    store.record_bug_reports(run_id, [REPORT])
    failed = store.claim_next_outbox_job("slack-worker", 10)
    store.fail_outbox_job(failed["id"], "slack-worker", "Slack returned HTTP 403", permanent=True)
    client = TestClient(api.app)

    unauthorized = client.post(f"/integrations/slack/outbox/{failed['id']}/retry")
    queued = client.post(
        f"/integrations/slack/outbox/{failed['id']}/retry",
        headers={"Authorization": "Bearer api-test-token"},
    )
    repeated = client.post(
        f"/integrations/slack/outbox/{failed['id']}/retry",
        headers={"Authorization": "Bearer api-test-token"},
    )
    wrong_provider = client.post(
        f"/integrations/jira/outbox/{failed['id']}/retry",
        headers={"Authorization": "Bearer api-test-token"},
    )

    assert unauthorized.status_code == 401
    assert queued.status_code == 202
    assert queued.json()["manual_retry_count"] == 1
    assert repeated.status_code == 409
    assert wrong_provider.status_code == 404
