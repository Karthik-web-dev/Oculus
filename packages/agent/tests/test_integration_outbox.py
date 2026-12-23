from __future__ import annotations

import asyncio
import os
from datetime import UTC, timedelta
from uuid import uuid4

import httpx
import pytest
from oculus.integrations.jira import JiraCloudAdapter, build_jira_delivery
from oculus.integrations.outbox_worker import OutboxWorker
from oculus.persistence import bug_events, integration_outbox
from oculus.run_store import RunStore
from sqlalchemy import delete, select, update

REPORT = {
    "id": "checkout-total", "severity": "P1", "title": "Checkout total differs",
    "category": "functional", "oracle_id": "spec-assertion",
    "symptom_signature": "Checkout total after discount is too high",
    "expected": "$10", "actual": "$12", "affected_paths": ["/checkout"],
}


def _record_bug(store: RunStore, app: dict):
    run_id = f"slack-run-{app['id']}"
    store.create(run_id, app["url"], app["spec"], application_id=app["id"], mode="real")
    store.update(run_id, status="completed")
    return store.record_bug_reports(run_id, [REPORT])[0], run_id


def _clear_outbox(store: RunStore) -> None:
    """Keep tests isolated when OCULUS_DATABASE_URL points to a shared PostgreSQL DB."""
    with store.engine.begin() as connection:
        connection.execute(delete(integration_outbox))


def test_bug_event_and_slack_outbox_insert_share_transaction_and_dedupe(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/secret")
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    bug, run_id = _record_bug(store, app)
    # Replaying the same run occurrence is idempotent and does not add a second notification.
    store.record_bug_reports(run_id, [REPORT])

    with store.engine.connect() as connection:
        rows = connection.execute(select(integration_outbox)).mappings().all()
    assert len(rows) == 1
    assert rows[0]["provider"] == "slack"
    assert rows[0]["bug_id"] == bug["id"]
    assert rows[0]["status"] == "queued"
    assert rows[0]["dedupe_key"].startswith("slack:")
    assert "secret" not in str(rows[0]["payload"])


def test_outbox_claim_ack_and_permanent_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/secret")
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    _record_bug(store, app)
    job = store.claim_next_outbox_job("slack-worker", 10)
    assert job["attempts"] == 1
    assert store.fail_outbox_job(job["id"], "slack-worker", "Slack returned permanent HTTP 403", permanent=True)
    assert store.outbox_counts() == {"failed": 1}


def test_transient_outbox_retry_uses_jitter_and_honors_provider_retry_after(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/secret")
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    _record_bug(store, app)
    job = store.claim_next_outbox_job("slack-worker", 10)
    before = store._now()
    assert store.fail_outbox_job(
        job["id"], "slack-worker", "Slack rate limited", retry_after_seconds=19,
    )
    with store.engine.connect() as connection:
        row = connection.execute(select(integration_outbox).where(
            integration_outbox.c.id == job["id"],
        )).mappings().one()
    available_at = row["available_at"]
    if available_at.tzinfo is None:
        available_at = available_at.replace(tzinfo=UTC)
    assert available_at >= before + timedelta(seconds=19)


def test_expired_outbox_lease_can_be_reclaimed_and_retried(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/secret")
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    _record_bug(store, app)
    first = store.claim_next_outbox_job("worker-old", 3)
    with store.engine.begin() as connection:
        connection.execute(update(integration_outbox).where(
            integration_outbox.c.id == first["id"],
        ).values(locked_until=store._now() - timedelta(seconds=1)))

    second = store.claim_next_outbox_job("worker-new", 3)
    assert second["id"] == first["id"]
    assert second["attempts"] == 2
    assert store.finish_outbox_job(second["id"], "worker-new")
    assert store.outbox_counts() == {"delivered": 1}


def test_outbox_is_not_created_without_webhook_configuration(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_SLACK_WEBHOOK_URL", raising=False)
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    _record_bug(store, app)
    assert store.outbox_counts() == {}
    assert store.list_outbox() == []


def test_outbox_worker_delivers_then_acknowledges(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/secret")
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    _record_bug(store, app)

    async def exercise():
        delivered = []
        completed = asyncio.Event()

        async def deliver(payload):
            delivered.append(payload)
            completed.set()

        worker = OutboxWorker(store, deliver, worker_id="test-slack-worker", poll_interval_s=0.01)
        task = worker.start()
        await asyncio.wait_for(completed.wait(), timeout=1)
        await worker.close()
        await task
        return delivered

    delivered = asyncio.run(exercise())
    assert len(delivered) == 1
    assert delivered[0]["title"] == REPORT["title"]
    assert store.outbox_counts() == {"delivered": 1}


def test_operator_retry_preserves_cumulative_attempt_audit_and_only_retries_failed_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T/B/secret")
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    _record_bug(store, app)
    job = store.claim_next_outbox_job("slack-worker", 10)
    assert job["total_attempts"] == 1
    assert store.fail_outbox_job(job["id"], "slack-worker", "Slack returned permanent HTTP 403", permanent=True)

    retried = store.retry_outbox_job("slack", job["id"])
    assert retried["status"] == "queued"
    assert retried["attempts"] == 0
    assert retried["total_attempts"] == 1
    assert retried["manual_retry_count"] == 1
    with pytest.raises(ValueError, match="Only failed"):
        store.retry_outbox_job("slack", job["id"])

    second = store.claim_next_outbox_job("slack-worker-2", 10)
    assert second["total_attempts"] == 2
    assert second["attempts"] == 1


def test_jira_sync_reference_is_transactional_provider_scoped_and_maps_one_issue(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_JIRA_BASE_URL", "https://oculus.atlassian.net")
    monkeypatch.setenv("OCULUS_JIRA_EMAIL", "bot@example.test")
    monkeypatch.setenv("OCULUS_JIRA_API_TOKEN", "private-jira-token")
    monkeypatch.setenv("OCULUS_JIRA_PROJECT_KEY", "OCULUS")
    monkeypatch.delenv("OCULUS_SLACK_WEBHOOK_URL", raising=False)
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    bug, _ = _record_bug(store, app)
    store.set_bug_status(bug["id"], "IN_PROGRESS")
    assert store.outbox_counts() == {}
    assert store.outbox_counts(provider="jira") == {"queued": 2}
    rows = store.list_outbox(provider="jira")
    assert len(rows) == 2
    with store.engine.connect() as connection:
        job = connection.execute(select(integration_outbox).where(
            integration_outbox.c.provider == "jira",
        ).order_by(integration_outbox.c.created_at, integration_outbox.c.id)).mappings().first()
        source_event = connection.execute(select(bug_events.c.id).where(
            bug_events.c.id == job["event_id"],
        )).first()
    assert source_event is not None
    assert job["payload"] == {"operation": "sync_bug", "application_id": app["id"], "bug_id": bug["id"]}
    assert "private-jira-token" not in str(job["payload"])

    claimed = store.claim_next_outbox_job("jira-worker", 10, provider="jira")
    assert claimed["provider"] == "jira"
    assert store.claim_next_outbox_job("jira-worker-2", 10, provider="jira") is None
    reservation = store.reserve_jira_mapping(app["id"], bug["id"], "OCULUS")
    assert reservation["state"] == "pending"
    store.mark_jira_create_attempted(app["id"], bug["id"])
    assert store.get_jira_mapping(app["id"], bug["id"])["create_attempted"] is True
    issue_number = uuid4().int % 1_000_000_000 + 1
    store.save_jira_issue_mapping(app["id"], bug["id"], {
        "id": str(issue_number), "key": f"OCULUS-{issue_number}",
        "browse_url": f"https://oculus.atlassian.net/browse/OCULUS-{issue_number}",
    })
    assert store.get_jira_mapping(app["id"], bug["id"])["state"] == "linked"
    assert store.list_jira_mappings()[0]["issue_key"] == f"OCULUS-{issue_number}"


def test_jira_sync_is_not_enqueued_without_complete_configuration(tmp_path, monkeypatch):
    for name in ("OCULUS_JIRA_BASE_URL", "OCULUS_JIRA_EMAIL", "OCULUS_JIRA_API_TOKEN", "OCULUS_JIRA_PROJECT_KEY"):
        monkeypatch.delenv(name, raising=False)
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    _record_bug(store, app)
    assert store.outbox_counts(provider="jira") == {}


def test_jira_delivery_creates_then_updates_from_latest_bug_state(tmp_path, monkeypatch):
    monkeypatch.setenv("OCULUS_JIRA_BASE_URL", "https://oculus.atlassian.net")
    monkeypatch.setenv("OCULUS_JIRA_EMAIL", "bot@example.test")
    monkeypatch.setenv("OCULUS_JIRA_API_TOKEN", "private-jira-token")
    monkeypatch.setenv("OCULUS_JIRA_PROJECT_KEY", "OCULUS")
    monkeypatch.delenv("OCULUS_SLACK_WEBHOOK_URL", raising=False)
    store = RunStore(tmp_path)
    _clear_outbox(store)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    bug, _ = _record_bug(store, app)
    requests = []
    issue_number = uuid4().int % 1_000_000_000 + 1

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/search/jql"):
            return httpx.Response(200, json={"issues": []})
        if request.method == "POST" and request.url.path.endswith("/issue"):
            return httpx.Response(201, json={"id": str(issue_number), "key": f"OCULUS-{issue_number}"})
        return httpx.Response(204)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = JiraCloudAdapter("https://oculus.atlassian.net", "bot@example.test", "token", "OCULUS", client=client)
    deliver = build_jira_delivery(adapter, store, "OCULUS")

    async def exercise():
        await deliver({"application_id": app["id"], "bug_id": bug["id"]})
        store.set_bug_status(bug["id"], "IN_PROGRESS")
        await deliver({"application_id": app["id"], "bug_id": bug["id"]})
        await client.aclose()

    asyncio.run(exercise())
    mapping = store.get_jira_mapping(app["id"], bug["id"])
    assert mapping["issue_key"] == f"OCULUS-{issue_number}" and mapping["state"] == "linked"
    assert [request.method for request in requests] == ["POST", "POST", "PUT"]
    assert "oculus-status-in_progress" in requests[-1].read().decode()


def test_postgresql_jira_outbox_serializes_concurrent_sync_jobs(tmp_path, monkeypatch):
    database_url = os.getenv("OCULUS_TEST_POSTGRES_URL")
    if not database_url:
        import pytest

        pytest.skip("Set OCULUS_TEST_POSTGRES_URL to run PostgreSQL integration coverage")
    monkeypatch.setenv("OCULUS_JIRA_BASE_URL", "https://oculus.atlassian.net")
    monkeypatch.setenv("OCULUS_JIRA_EMAIL", "bot@example.test")
    monkeypatch.setenv("OCULUS_JIRA_API_TOKEN", "private-jira-token")
    monkeypatch.setenv("OCULUS_JIRA_PROJECT_KEY", "OCULUS")
    app_id = f"jira-lock-{uuid4().hex}"
    store = RunStore(tmp_path, database_url)
    _clear_outbox(store)
    app = store.create_application("Jira lock", "https://jira-lock.example.test/", "Test Jira lock", application_id=app_id)
    bug, _ = _record_bug(store, app)
    store.set_bug_status(bug["id"], "IN_PROGRESS")
    first = store.claim_next_outbox_job("jira-lock-one", 30, provider="jira")
    assert first is not None
    second_claim = store.claim_next_outbox_job("jira-lock-two", 30, provider="jira")
    assert second_claim is None, f"first={first['id']} second={second_claim and second_claim['id']}"
    assert store.finish_outbox_job(first["id"], "jira-lock-one")
    second = store.claim_next_outbox_job("jira-lock-two", 30, provider="jira")
    assert second is not None and second["bug_id"] == bug["id"]
