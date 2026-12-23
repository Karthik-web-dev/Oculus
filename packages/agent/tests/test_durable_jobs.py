from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from oculus.persistence import run_jobs, schedules
from oculus.run_store import RunStore
from sqlalchemy import update


def test_enqueue_claim_heartbeat_and_retry_are_durable_and_idempotent(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    payload = {"url": app["url"], "spec": app["spec"], "application_id": app["id"], "mode": "real"}
    run_id, created = store.enqueue_run(
        "run-job-1", app["url"], app["spec"], application_id=app["id"], deployment_id=None,
        mode="real", scan_mode="full", payload=payload, trigger_key="hook:deployment-1",
    )
    duplicate_id, duplicate_created = store.enqueue_run(
        "run-job-2", app["url"], app["spec"], application_id=app["id"], deployment_id=None,
        mode="real", scan_mode="full", payload=payload, trigger_key="hook:deployment-1",
    )

    assert (run_id, created) == ("run-job-1", True)
    assert (duplicate_id, duplicate_created) == ("run-job-1", False)
    job = store.claim_next_job("worker-a", 10)
    assert job["run_id"] == "run-job-1"
    assert job["attempts"] == 1
    assert store.get("run-job-1")["status"] == "running"
    assert store.heartbeat_job("run-job-1", "worker-a", 10)
    assert store.finish_job("run-job-1", "worker-a", "failed", "temporary")
    assert store.get("run-job-1")["status"] == "queued"
    assert store.claim_next_job("worker-b", 10) is None


def test_expired_lease_recovers_and_exhausted_attempts_fail(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    store.enqueue_run(
        "run-job-expired", app["url"], app["spec"], application_id=app["id"], deployment_id=None,
        mode="real", scan_mode="full", payload={"url": app["url"]}, max_attempts=1,
    )
    store.claim_next_job("worker-old", 3)
    with store.engine.begin() as connection:
        connection.execute(update(run_jobs).where(run_jobs.c.run_id == "run-job-expired").values(
            locked_until=store._now() - timedelta(seconds=1),
        ))

    assert store.recover_expired_jobs() == 1
    assert store.get("run-job-expired")["status"] == "failed"
    assert store.claim_next_job("worker-new", 3) is None


def test_recovery_does_not_reexecute_run_completed_before_worker_ack(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    store.enqueue_run(
        "run-job-terminal", app["url"], app["spec"], application_id=app["id"], deployment_id=None,
        mode="real", scan_mode="full", payload={"url": app["url"]},
    )
    store.claim_next_job("worker-lost", 3)
    store.update("run-job-terminal", status="completed")
    with store.engine.begin() as connection:
        connection.execute(update(run_jobs).where(run_jobs.c.run_id == "run-job-terminal").values(
            locked_until=store._now() - timedelta(seconds=1),
        ))

    assert store.claim_next_job("worker-new", 3) is None
    with store.engine.connect() as connection:
        job = connection.execute(run_jobs.select().where(run_jobs.c.run_id == "run-job-terminal")).mappings().one()
    assert job["status"] == "completed"


def test_due_schedule_creates_one_run_job_and_advances_next_time(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    schedule = store.create_schedule(app["id"], 60, "Asia/Kolkata")
    with store.engine.begin() as connection:
        connection.execute(update(schedules).where(schedules.c.id == schedule["id"]).values(
            next_run_at=store._now() - timedelta(seconds=1),
        ))

    assert store.enqueue_due_schedules() == 1
    assert store.enqueue_due_schedules() == 0
    with store.engine.connect() as connection:
        jobs = connection.execute(run_jobs.select()).mappings().all()
    assert len(jobs) == 1
    assert jobs[0]["trigger_key"].startswith(f"schedule:{schedule['id']}:")
    assert jobs[0]["payload"]["application_revision"] == app["revision"]
    assert store.get(jobs[0]["run_id"])["status"] == "queued"
    assert store.list_schedules(app["id"])[0]["next_run_at"]


def test_schedules_validate_application_and_can_be_deleted(tmp_path):
    store = RunStore(tmp_path)

    assert store.create_schedule("missing", 60, "UTC") is None
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    schedule = store.create_schedule(app["id"], 60, "UTC")
    assert store.delete_schedule(schedule["id"])
    assert not store.delete_schedule(schedule["id"])


def test_schedule_pause_resume_and_edit_prevent_overdue_catchup(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    schedule = store.create_schedule(app["id"], 60, "UTC")
    with store.engine.begin() as connection:
        connection.execute(update(schedules).where(schedules.c.id == schedule["id"]).values(
            next_run_at=store._now() - timedelta(hours=3),
        ))

    paused = store.set_schedule_enabled(schedule["id"], False)
    assert paused["enabled"] is False
    assert store.enqueue_due_schedules() == 0
    assert store.get(schedule["id"]) is None

    before_resume = store._now()
    resumed = store.set_schedule_enabled(schedule["id"], True)
    assert resumed["enabled"] is True
    assert datetime.fromisoformat(resumed["next_run_at"]) > before_resume
    assert store.enqueue_due_schedules() == 0

    edited = store.update_schedule(schedule["id"], interval_seconds=300, timezone="Asia/Kolkata")
    assert edited["interval_seconds"] == 300
    assert edited["timezone"] == "Asia/Kolkata"
    assert datetime.fromisoformat(edited["next_run_at"]) > store._now()
    no_op = store.update_schedule(schedule["id"], interval_seconds=300, timezone="Asia/Kolkata")
    assert no_op["updated_at"] == edited["updated_at"]
    assert store.update_schedule("missing-schedule", enabled=False) is None


def test_schedule_store_rejects_invalid_interval_and_time_zone(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    with pytest.raises(ValueError, match="interval"):
        store.create_schedule(app["id"], 59, "UTC")
    with pytest.raises(ValueError, match="time zone"):
        store.create_schedule(app["id"], 60, "Mars/Base")
    schedule = store.create_schedule(app["id"], 60, "UTC")
    with pytest.raises(ValueError, match="interval"):
        store.update_schedule(schedule["id"], interval_seconds=2_592_001)
    with pytest.raises(ValueError, match="time zone"):
        store.update_schedule(schedule["id"], timezone="Mars/Base")
