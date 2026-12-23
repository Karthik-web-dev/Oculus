import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest
from alembic import command
from alembic.config import Config
from oculus.persistence import schedules
from oculus.run_store import RunStore
from sqlalchemy import create_engine, inspect


def test_fresh_database_migrates_application_bug_and_surface_history(tmp_path, monkeypatch):
    monkeypatch.delenv("OCULUS_DATABASE_URL", raising=False)
    database_path = tmp_path / "migration.sqlite3"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{database_path.as_posix()}")

    command.upgrade(config, "head")

    inspector = inspect(create_engine(f"sqlite+pysqlite:///{database_path.as_posix()}"))
    assert {"applications", "application_deployments", "qa_runs", "run_jobs", "schedules", "bug_verifications", "integration_outbox", "integration_webhook_events", "verification_jobs", "bugs", "bug_occurrences", "bug_events", "surface_snapshots", "test_plan_snapshots", "jira_issue_mappings"} <= set(inspector.get_table_names())
    assert "scan_mode" in {column["name"] for column in inspector.get_columns("qa_runs")}
    assert {"revision"} <= {column["name"] for column in inspector.get_columns("applications")}
    assert {"deployment_id"} <= {column["name"] for column in inspector.get_columns("qa_runs")}
    constraints = inspector.get_unique_constraints("bug_occurrences")
    assert any(item["column_names"] == ["bug_id", "run_id"] for item in constraints)
    outbox_columns = {column["name"] for column in inspector.get_columns("integration_outbox")}
    assert {"total_attempts", "manual_retry_count"} <= outbox_columns


def test_postgresql_persists_concurrent_bug_occurrences_and_surface_snapshots(tmp_path):
    database_url = os.getenv("OCULUS_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("Set OCULUS_TEST_POSTGRES_URL to run PostgreSQL integration coverage")
    store = RunStore(tmp_path, database_url)
    application_id = f"pg-test-{os.getpid()}-{time.time_ns()}"
    application = store.create_application(
        "PG integration", "https://pg-integration.example", "Exercise checkout",
        application_id=application_id,
    )
    run_ids = [f"{application_id}-{index}" for index in range(2)]
    for run_id in run_ids:
        store.create(run_id, application["url"], application["spec"], application_id=application["id"])
        store.update(run_id, status="completed")

    report = {
        "id": "checkout-total", "severity": "P1", "title": "Checkout total differs",
        "category": "functional", "oracle_id": "spec-assertion",
        "symptom_signature": "Checkout total is wrong", "expected": "$10", "actual": "$12",
        "affected_paths": ["/checkout"],
    }
    gate = Barrier(2)

    def record(run_id: str):
        gate.wait(timeout=5)
        return store.record_bug_reports(run_id, [report])[0]

    with ThreadPoolExecutor(max_workers=2) as executor:
        left, right = [future.result(timeout=10) for future in [
            executor.submit(record, run_ids[0]), executor.submit(record, run_ids[1]),
        ]]
    assert left["id"] == right["id"]
    assert left["occurrence_count"] + right["occurrence_count"] >= 2
    assert {item["run_id"] for item in store.get_bug(left["id"])["occurrences"]} == set(run_ids)

    replay = store.record_bug_reports(run_ids[0], [report])[0]
    assert replay["occurrence_count"] == 2
    assert {item["run_id"] for item in replay["occurrences"]} == set(run_ids)

    payload = {"url": application["url"], "spec": application["spec"]}
    first_id, first_created = store.enqueue_run(
        f"pg-job-{os.getpid()}-first", application["url"], application["spec"],
        application_id=application["id"], deployment_id=None, mode="real", scan_mode="full",
        payload=payload, trigger_key=f"pg-trigger-{os.getpid()}",
    )
    duplicate_id, duplicate_created = store.enqueue_run(
        f"pg-job-{os.getpid()}-duplicate", application["url"], application["spec"],
        application_id=application["id"], deployment_id=None, mode="real", scan_mode="full",
        payload=payload, trigger_key=f"pg-trigger-{os.getpid()}",
    )
    assert (first_id, first_created) == (f"pg-job-{os.getpid()}-first", True)
    assert (duplicate_id, duplicate_created) == (first_id, False)

    store.record_surface_fingerprints(run_ids[0], {"anonymous:/checkout": "sha256:test"})
    assert store.latest_surface_fingerprints(application["id"]) == {"anonymous:/checkout": "sha256:test"}
    snapshot = store.record_test_plan(
        run_ids[0], application_revision=application["revision"],
        spec_fingerprint="pg-spec", surface_fingerprint="pg-surface", surface_complete=True,
        test_cases=[{"id": "pg-checkout", "dependency_surfaces": ["anonymous:/checkout"]}],
        dependency_provenance=[{"test_id": "pg-checkout", "surfaces": ["anonymous:/checkout"],
                                "complete": True}],
        dependencies_complete=True, plan_schema_version=2,
    )
    assert snapshot["application_id"] == application["id"]
    reopened = RunStore(tmp_path, database_url)
    assert reopened.get_test_plan(run_ids[0])["dependencies_complete"] is True
    listed, listed_total = reopened.list(limit=10, offset=0, application_id=application["id"])
    assert listed_total == 3
    assert {item["run_id"] for item in listed} == {*run_ids, first_id}
    candidate = reopened.latest_test_plan_candidate(
        application["id"], application_revision=application["revision"], deployment_id=None,
        request_spec=application["spec"], plan_schema_version=2,
    )
    assert candidate["run_id"] == run_ids[0]


def test_postgresql_schedule_pause_racing_due_tick_does_not_enqueue(tmp_path):
    database_url = os.getenv("OCULUS_TEST_POSTGRES_URL")
    if not database_url:
        pytest.skip("Set OCULUS_TEST_POSTGRES_URL to run PostgreSQL integration coverage")
    store = RunStore(tmp_path, database_url)
    application = store.create_application(
        "Schedule race", "https://schedule-race.example", "Check schedule race",
        application_id=f"schedule-race-{os.getpid()}-{time.time_ns()}",
    )
    schedule = store.create_schedule(application["id"], 60, "UTC")
    with store.engine.begin() as connection:
        connection.execute(schedules.update().where(schedules.c.id == schedule["id"]).values(
            next_run_at=store._now() - timedelta(seconds=1),
        ))

    connection = store.engine.connect()
    transaction = connection.begin()
    connection.execute(schedules.select().where(schedules.c.id == schedule["id"]).with_for_update()).one()
    started = Event()

    def pause_schedule():
        started.set()
        return store.set_schedule_enabled(schedule["id"], False)

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            paused = executor.submit(pause_schedule)
            assert started.wait(timeout=3)
            assert store.enqueue_due_schedules() == 0
            transaction.commit()
            assert paused.result(timeout=5)["enabled"] is False
        assert store.enqueue_due_schedules() == 0
    finally:
        if transaction.is_active:
            transaction.rollback()
        connection.close()
