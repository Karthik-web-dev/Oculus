from __future__ import annotations

from oculus.run_store import RunStore

REPORT = {
    "id": "checkout-total", "severity": "P1", "title": "Checkout total differs",
    "category": "functional", "oracle_id": "spec-assertion",
    "symptom_signature": "Checkout total after discount is too high",
    "expected": "$10", "actual": "$12", "affected_paths": ["/checkout"],
}


def _bug_fixture(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    deployment = store.record_deployment(
        app["id"], deployment_key="build-1", target_url=app["url"], environment="staging",
    )
    store.create("bug-run-1", app["url"], app["spec"], application_id=app["id"],
                 deployment_id=deployment["id"], mode="real")
    store.update("bug-run-1", status="completed")
    bug = store.record_bug_reports("bug-run-1", [REPORT])[0]
    return store, bug, deployment


def test_only_matching_evidence_backed_pass_resolves_and_fail_reopens(tmp_path):
    store, bug, deployment = _bug_fixture(tmp_path)
    attempt = store.begin_bug_verification(
        bug["id"], deployment_id=deployment["id"], run_id="bug-run-1", repro_path="repro.spec.ts",
    )

    resolved = store.complete_bug_verification(attempt["id"], status="PASS", output_tail="PASS")

    assert resolved["status"] == "RESOLVED"
    assert resolved["last_verified_at"] is not None
    assert resolved["verifications"][0]["status"] == "PASS"
    assert resolved["timeline"][-1]["event_type"] == "VERIFIED_RESOLVED"

    second = store.begin_bug_verification(
        bug["id"], deployment_id=deployment["id"], run_id="bug-run-1", repro_path="repro.spec.ts",
    )
    reopened = store.complete_bug_verification(second["id"], status="FAIL", output_tail="still failing")
    assert reopened["status"] == "REOPENED"
    assert reopened["last_verified_at"] == resolved["last_verified_at"]
    assert reopened["timeline"][-1]["event_type"] == "REOPENED"


def test_infrastructure_error_does_not_change_bug_lifecycle(tmp_path):
    store, bug, deployment = _bug_fixture(tmp_path)
    attempt = store.begin_bug_verification(
        bug["id"], deployment_id=deployment["id"], run_id="bug-run-1", repro_path=None,
    )

    result = store.complete_bug_verification(
        attempt["id"], status="ERROR", output_tail="Node unavailable",
    )

    assert result["status"] == "OPEN"
    assert result["last_verified_at"] is None
    assert result["verifications"][0]["status"] == "ERROR"
    assert result["timeline"][-1]["event_type"] == "VERIFICATION_ERROR"


def test_recurrence_during_verification_makes_pass_stale_and_does_not_resolve(tmp_path):
    store, bug, deployment = _bug_fixture(tmp_path)
    attempt = store.begin_bug_verification(
        bug["id"], deployment_id=deployment["id"], run_id="bug-run-1", repro_path="repro.spec.ts",
    )
    store.create("bug-run-2", deployment["target_url"], "Check checkout", application_id=bug["application_id"],
                 deployment_id=deployment["id"], mode="real")
    store.update("bug-run-2", status="completed")
    store.record_bug_reports("bug-run-2", [REPORT])

    result = store.complete_bug_verification(attempt["id"], status="PASS", output_tail="PASS")

    assert result["status"] == "OPEN"
    assert result["last_verified_at"] is None
    assert result["timeline"][-1]["event_type"] == "VERIFICATION_STALE"


def test_verification_is_bound_to_bug_application_and_occurrence_run(tmp_path):
    store, bug, deployment = _bug_fixture(tmp_path)
    other = store.create_application("Other", "https://other.example.test/", "Other")
    foreign = store.record_deployment(
        other["id"], deployment_key="other-build", target_url=other["url"], environment="test",
    )

    try:
        store.begin_bug_verification(bug["id"], deployment_id=foreign["id"], run_id="bug-run-1", repro_path=None)
    except ValueError as error:
        assert "does not belong" in str(error)
    else:
        raise AssertionError("foreign deployment must be rejected")
    try:
        store.begin_bug_verification(bug["id"], deployment_id=deployment["id"], run_id="other-run", repro_path=None)
    except ValueError as error:
        assert "not an occurrence" in str(error)
    else:
        raise AssertionError("unrelated repro run must be rejected")
