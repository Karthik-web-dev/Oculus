from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from oculus.persistence import bugs as bugs_table
from oculus.run_store import RunStore, bug_fingerprint
from sqlalchemy import update


def _report(*, title: str = "Checkout total is wrong", signature: str = "Total differs after discount",
            path: str = "/checkout") -> dict:
    return {
        "id": "report-1",
        "severity": "P1",
        "title": title,
        "category": "functional",
        "oracle_id": "spec-assertion",
        "symptom_signature": signature,
        "expected": "The total is $10.",
        "actual": "The total is $12.",
        "affected_paths": [path],
    }


def test_application_run_and_bug_history_survive_store_recreation(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application(
        "Shop", "http://localhost:3100/", "Test checkout", environment="staging",
        critical_paths=["/checkout"],
    )
    store.create("run-1", "http://localhost:3100/", "Test checkout", application_id=app["id"])
    store.update("run-1", status="completed")

    first = store.record_bug_reports("run-1", [_report()])
    assert len(first) == 1
    bug_id = first[0]["id"]
    store.record_bug_reports("run-1", [_report()])
    assert store.get_bug(bug_id)["occurrence_count"] == 1

    reopened_store = RunStore(tmp_path)
    assert reopened_store.get_application(app["id"])["run_count"] == 1
    bug = reopened_store.get_bug(bug_id)
    assert bug["status"] == "OPEN"
    assert bug["occurrence_count"] == 1
    assert len(bug["occurrences"]) == 1
    assert [item["event_type"] for item in bug["timeline"]] == ["DISCOVERED", "CONFIRMED"]


def test_same_defect_across_runs_creates_one_bug_and_two_occurrences(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "http://localhost:3100", "Spec")
    for run_id in ("run-a", "run-b"):
        store.create(run_id, "http://localhost:3100", "Spec", application_id=app["id"])
        store.update(run_id, status="completed")
        result = store.record_bug_reports(run_id, [_report()])
        assert len(result) == 1

    bugs, total = store.list_bugs(application_id=app["id"])
    assert total == 1
    assert bugs[0]["occurrence_count"] == 2
    assert {item["run_id"] for item in bugs[0]["occurrences"]} == {"run-a", "run-b"}
    assert [item["event_type"] for item in bugs[0]["timeline"]] == [
        "DISCOVERED", "CONFIRMED", "OCCURRENCE",
    ]


def test_distinct_symptoms_or_surfaces_get_distinct_fingerprints():
    base = _report()
    assert bug_fingerprint(base) == bug_fingerprint({**base, "id": "report-2"})
    assert bug_fingerprint(base) != bug_fingerprint({**base, "symptom_signature": "Duplicate order created"})
    assert bug_fingerprint(base) != bug_fingerprint({**base, "affected_paths": ["/profile"]})
    assert bug_fingerprint({**base, "symptom_signature": "The page skips 20 results"}) != bug_fingerprint(
        {**base, "symptom_signature": "The page skips 30 results"},
    )
    assert bug_fingerprint({**base, "symptom_signature": "Request 7b2d7e3a-75cb-4d18-89b7-2ee5b29e5e11 failed"}) == bug_fingerprint(
        {**base, "symptom_signature": "Request 617d881e-a4ea-48cb-a513-9f2bdceea320 failed"},
    )


def test_incomplete_runs_do_not_create_persistent_bugs(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "http://localhost:3100", "Spec")
    store.create("run-queued", "http://localhost:3100", "Spec", application_id=app["id"])
    assert store.record_bug_reports("run-queued", [_report()]) == []
    assert store.list_bugs()[1] == 0


def test_fixture_run_reports_do_not_enter_live_bug_history(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "http://localhost:3100", "Spec")
    store.create("fixture-run", "http://localhost:3100", "Spec", application_id=app["id"], mode="fixture")
    store.update("fixture-run", status="completed")

    assert store.record_bug_reports("fixture-run", [_report()]) == []
    assert store.list_bugs(application_id=app["id"])[1] == 0


def test_manual_triage_is_audited_and_cannot_assert_resolution_without_evidence(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "http://localhost:3100", "Spec")
    store.create("run-done", "http://localhost:3100", "Spec", application_id=app["id"])
    store.update("run-done", status="completed")
    bug = store.record_bug_reports("run-done", [_report()])[0]

    updated = store.set_bug_status(bug["id"], "IN_PROGRESS")
    assert updated["status"] == "IN_PROGRESS"
    assert updated["timeline"][-1]["event_type"] == "STATUS_CHANGED"
    assert updated["timeline"][-1]["old_status"] == "OPEN"
    assert updated["timeline"][-1]["new_status"] == "IN_PROGRESS"
    try:
        store.set_bug_status(bug["id"], "RESOLVED")
    except ValueError as exc:
        assert "evidence" in str(exc)
    else:
        raise AssertionError("Manual triage must not resolve a bug without verification evidence")


def test_concurrent_first_seen_creates_one_bug_and_preserves_both_occurrences(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "http://localhost:3100", "Spec")
    for run_id in ("run-left", "run-right"):
        store.create(run_id, "http://localhost:3100", "Spec", application_id=app["id"])
        store.update(run_id, status="completed")
    gate = Barrier(2)

    def record(run_id: str):
        gate.wait(timeout=5)
        return store.record_bug_reports(run_id, [_report()])[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(record, "run-left")
        right = pool.submit(record, "run-right")
        found = [left.result(timeout=10), right.result(timeout=10)]

    assert found[0]["id"] == found[1]["id"]
    bugs, total = store.list_bugs(application_id=app["id"])
    assert total == 1
    assert bugs[0]["occurrence_count"] == 2
    assert {item["run_id"] for item in bugs[0]["occurrences"]} == {"run-left", "run-right"}


def test_new_occurrence_reopens_a_verified_bug(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "http://localhost:3100", "Spec")
    store.create("run-before-fix", "http://localhost:3100", "Spec", application_id=app["id"])
    store.update("run-before-fix", status="completed")
    bug = store.record_bug_reports("run-before-fix", [_report()])[0]
    with store.engine.begin() as connection:
        connection.execute(update(bugs_table).where(bugs_table.c.id == bug["id"]).values(status="RESOLVED"))

    store.create("run-after-regression", "http://localhost:3100", "Spec", application_id=app["id"])
    store.update("run-after-regression", status="completed")
    reopened = store.record_bug_reports("run-after-regression", [_report()])[0]
    assert reopened["status"] == "REOPENED"
    assert reopened["timeline"][-1]["event_type"] == "REOPENED"
