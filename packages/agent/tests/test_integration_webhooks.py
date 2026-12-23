from __future__ import annotations

import hashlib
import hmac
import json
import time
from uuid import uuid4

import pytest
from oculus.integrations.webhooks import (
    parse_jira_resolution_event,
    parse_linear_resolution_event,
    verify_jira_webhook,
    verify_linear_webhook,
)
from oculus.persistence import (
    bug_verifications,
    integration_webhook_events,
    verification_jobs,
)
from oculus.run_store import RunStore
from sqlalchemy import select

REPORT = {
    "id": "checkout-total", "severity": "P1", "title": "Checkout total differs",
    "category": "functional", "oracle_id": "spec-assertion",
    "symptom_signature": "Checkout total after discount is too high",
    "expected": "$10", "actual": "$12", "affected_paths": ["/checkout"],
}
JIRA_SECRET = "jira-webhook-secret-with-sufficient-entropy"
LINEAR_SECRET = "linear-webhook-secret-with-sufficient-entropy"


def _jira_body(*, status: str = "Done", timestamp: int | None = None) -> bytes:
    return json.dumps({
        "webhookEvent": "jira:issue_updated",
        "timestamp": timestamp or int(time.time() * 1000),
        "issue": {"id": "10042", "fields": {
            "status": {"name": status, "statusCategory": {"key": "done" if status == "Done" else "indeterminate"}},
        }},
        "changelog": {"id": "9876", "items": [{"field": "status", "fromString": "Open", "toString": status}]},
    }, separators=(",", ":")).encode()


def _linear_body(*, state_type: str = "completed", timestamp: int | None = None, issue_id: str | None = None) -> bytes:
    return json.dumps({
        "type": "Issue", "action": "update", "webhookTimestamp": timestamp or int(time.time() * 1000),
        "updatedFrom": {"stateId": "old-state"},
        "data": {"id": issue_id or str(uuid4()), "state": {"id": "new-state", "type": state_type, "name": "Done"}},
    }, separators=(",", ":")).encode()


def _record_linked_bug(store: RunStore, provider: str):
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    deployment = store.record_deployment(
        app["id"], deployment_key="build-1", target_url=app["url"], environment="staging",
    )
    run_id = f"webhook-bug-run-{uuid4().hex}"
    store.create(run_id, app["url"], app["spec"], application_id=app["id"],
                 deployment_id=deployment["id"], mode="real")
    store.update(run_id, status="completed")
    bug = store.record_bug_reports(run_id, [REPORT])[0]
    issue_number = uuid4().int % 1_000_000_000 + 1
    external_id = str(issue_number) if provider == "jira" else str(uuid4())
    issue_key = f"OCULUS-{issue_number}" if provider == "jira" else f"ARG-{issue_number}"
    url = (f"https://oculus.atlassian.net/browse/{issue_key}" if provider == "jira"
           else f"https://linear.app/oculus/issue/{issue_key}/checkout-total-differs")
    store.reserve_issue_mapping(provider, app["id"], bug["id"], "OCULUS" if provider == "jira" else str(uuid4()))
    store.save_external_issue_mapping(provider, app["id"], bug["id"], {
        "id": external_id, "key": issue_key, "browse_url": url,
    })
    return app, bug, deployment, external_id, run_id


def test_jira_signature_and_resolved_status_are_validated():
    body = _jira_body()
    signature = "sha256=" + hmac.new(JIRA_SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert verify_jira_webhook(JIRA_SECRET, signature, body)
    assert not verify_jira_webhook(JIRA_SECRET, signature, body + b" ")
    assert parse_jira_resolution_event(body)["external_issue_id"] == "10042"
    assert parse_jira_resolution_event(_jira_body(status="In Progress")) is None


def test_jira_webhook_rejects_stale_timestamp():
    body = _jira_body(timestamp=int(time.time() * 1000) - 600_000)
    with pytest.raises(ValueError, match="stale"):
        parse_jira_resolution_event(body)


def test_linear_signature_and_resolved_status_are_validated():
    delivery_id = str(uuid4())
    body = _linear_body()
    signature = hmac.new(LINEAR_SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert verify_linear_webhook(LINEAR_SECRET, signature, body)
    assert not verify_linear_webhook(LINEAR_SECRET, signature, body + b" ")
    assert parse_linear_resolution_event(body, delivery_id)["delivery_id"] == delivery_id
    assert parse_linear_resolution_event(_linear_body(state_type="started"), delivery_id) is None
    inconsistent = _linear_body(state_type="started").replace(b'"name":"Done"', b'"name":"In Progress"')
    assert parse_linear_resolution_event(inconsistent, delivery_id) is None
    assert parse_linear_resolution_event(body, "not-a-uuid") is None


def test_linear_webhook_rejects_stale_timestamp():
    body = _linear_body(timestamp=int(time.time() * 1000) - 120_000)
    with pytest.raises(ValueError, match="stale"):
        parse_linear_resolution_event(body, str(uuid4()))


@pytest.mark.parametrize("provider", ["jira", "linear"])
def test_issue_resolution_delivery_is_durable_idempotent_and_worker_claimable(tmp_path, provider):
    store = RunStore(tmp_path)
    _app, bug, deployment, issue_id, run_id = _record_linked_bug(store, provider)
    delivery_id = f"{provider}-{uuid4().hex}"
    digest = hashlib.sha256(b"signed payload").hexdigest()

    first = store.enqueue_issue_resolution_verification(provider, delivery_id, issue_id, digest)
    second = store.enqueue_issue_resolution_verification(provider, delivery_id, issue_id, digest)

    assert first["status"] == "queued"
    assert first["verification_id"] == second["verification_id"]
    assert second["duplicate"] is True
    assert store.get_bug(bug["id"])["status"] == "PENDING_VERIFICATION"
    with store.engine.connect() as connection:
        verifications = connection.execute(select(bug_verifications).where(
            bug_verifications.c.bug_id == bug["id"],
        )).mappings().all()
        jobs = connection.execute(select(verification_jobs).where(
            verification_jobs.c.provider == provider,
            verification_jobs.c.delivery_id == delivery_id,
        )).mappings().all()
        events = connection.execute(select(integration_webhook_events).where(
            integration_webhook_events.c.provider == provider,
            integration_webhook_events.c.delivery_id == delivery_id,
        )).mappings().all()
    assert len(verifications) == len(jobs) == len(events) == 1
    assert events[0]["payload_sha256"] == digest
    if store.database_url.startswith("sqlite"):
        claimed = store.claim_next_verification_job("verification-worker", 180)
        assert claimed["verification_id"] == first["verification_id"]
        assert claimed["bug_id"] == bug["id"]
        assert claimed["deployment_id"] == deployment["id"]
        assert claimed["run_id"] == run_id
        assert store.claim_next_verification_job("other-worker", 180) is None


def test_unmapped_issue_event_is_acknowledged_without_creating_a_verification(tmp_path):
    store = RunStore(tmp_path)
    delivery_id = f"delivery-unknown-{uuid4().hex}"
    result = store.enqueue_issue_resolution_verification(
        "jira", delivery_id, str(uuid4().int % 1_000_000_000 + 1),
        hashlib.sha256(b"event").hexdigest(),
    )
    assert result["status"] == "ignored_unmapped"
    with store.engine.connect() as connection:
        jobs = connection.execute(select(verification_jobs).where(
            verification_jobs.c.delivery_id == delivery_id,
        )).mappings().all()
    if store.database_url.startswith("sqlite"):
        assert store.claim_next_verification_job("worker") is None
    else:
        assert not jobs


def test_conflicting_reused_delivery_identifier_is_rejected(tmp_path):
    store = RunStore(tmp_path)
    _app, _bug, _deployment, issue_id, _run_id = _record_linked_bug(store, "jira")
    delivery_id = f"same-{uuid4().hex}"
    store.enqueue_issue_resolution_verification(
        "jira", delivery_id, issue_id, hashlib.sha256(b"first").hexdigest(),
    )
    with pytest.raises(ValueError, match="different payload"):
        store.enqueue_issue_resolution_verification(
            "jira", delivery_id, issue_id, hashlib.sha256(b"second").hexdigest(),
        )
