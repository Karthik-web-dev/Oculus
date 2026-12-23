from __future__ import annotations

import pytest
from oculus.run_store import RunStore


def _setup_run(store: RunStore, run_id: str = "plan-run", *, mode: str = "real"):
    app = store.create_application("Shop", "https://shop.example", "Check checkout")
    store.create(run_id, app["url"], app["spec"], application_id=app["id"], mode=mode)
    store.update(run_id, status="completed")
    return app


def _plan(store: RunStore, run_id: str, application_revision: int):
    return store.record_test_plan(
        run_id,
        application_revision=application_revision,
        spec_fingerprint="spec-sha256",
        surface_fingerprint="surface-sha256",
        surface_complete=True,
        test_cases=[{"id": "checkout", "steps": [], "dependency_surfaces": ["anonymous:/checkout"],
                     "dependencies_complete": True}],
        dependency_provenance=[{"test_id": "checkout", "surfaces": ["anonymous:/checkout"], "complete": True}],
        dependencies_complete=True,
    )


def test_plan_snapshot_is_immutable_restart_durable_and_compatibility_checked(tmp_path):
    store = RunStore(tmp_path)
    app = _setup_run(store)
    snapshot = _plan(store, "plan-run", app["revision"])
    assert snapshot["run_id"] == "plan-run"
    with pytest.raises(ValueError, match="immutable"):
        store.record_test_plan(
            "plan-run", application_revision=app["revision"], spec_fingerprint="different",
            surface_fingerprint="surface-sha256", surface_complete=True,
            test_cases=[], dependency_provenance=[], dependencies_complete=False,
        )

    reopened = RunStore(tmp_path)
    assert reopened.get_test_plan("plan-run")["test_cases"][0]["id"] == "checkout"
    assert reopened.list_test_plans(app["id"])[1] == 1
    assert reopened.latest_test_plan_candidate(
        app["id"], application_revision=app["revision"], deployment_id=None,
        spec_fingerprint="spec-sha256", surface_fingerprint="surface-sha256",
    )["run_id"] == "plan-run"
    assert reopened.latest_test_plan_candidate(
        app["id"], application_revision=app["revision"] + 1, deployment_id=None,
        spec_fingerprint="spec-sha256", surface_fingerprint="surface-sha256",
    ) is None


def test_incomplete_plans_are_stored_but_never_reusable(tmp_path):
    store = RunStore(tmp_path)
    app = _setup_run(store)
    store.record_test_plan(
        "plan-run", application_revision=app["revision"], spec_fingerprint="spec",
        surface_fingerprint="surface", surface_complete=False,
        test_cases=[{"id": "unknown", "dependency_surfaces": [], "dependencies_complete": False}],
        dependency_provenance=[{"test_id": "unknown", "surfaces": [], "complete": False}],
        dependencies_complete=False,
    )
    assert store.get_test_plan("plan-run") is not None
    assert store.latest_test_plan_candidate(
        app["id"], application_revision=app["revision"], deployment_id=None,
        spec_fingerprint="spec", surface_fingerprint="surface",
    ) is None


def test_fixture_and_incomplete_runs_cannot_create_snapshots(tmp_path):
    store = RunStore(tmp_path)
    fixture = _setup_run(store, "fixture-run", mode="fixture")
    assert store.record_test_plan(
        "fixture-run", application_revision=fixture["revision"], spec_fingerprint="s",
        surface_fingerprint="f", surface_complete=True, test_cases=[],
        dependency_provenance=[], dependencies_complete=True,
    ) is None

    app = store.create_application("Pending", "https://pending.example", "spec")
    store.create("pending-run", app["url"], app["spec"], application_id=app["id"])
    assert store.record_test_plan(
        "pending-run", application_revision=app["revision"], spec_fingerprint="s",
        surface_fingerprint="f", surface_complete=True, test_cases=[],
        dependency_provenance=[], dependencies_complete=True,
    ) is None


def test_snapshot_rejects_oversized_serialized_plan(tmp_path):
    store = RunStore(tmp_path)
    app = _setup_run(store)
    with pytest.raises(ValueError, match="1 MB"):
        store.record_test_plan(
            "plan-run", application_revision=app["revision"], spec_fingerprint="s",
            surface_fingerprint="f", surface_complete=True,
            test_cases=[{"id": "oversized", "payload": "x" * 1_000_001}],
            dependency_provenance=[], dependencies_complete=False,
        )


def test_cache_candidate_query_scopes_revision_deployment_request_spec_and_schema(tmp_path):
    store = RunStore(tmp_path)
    app = _setup_run(store)
    store.record_test_plan(
        "plan-run", application_revision=app["revision"], spec_fingerprint="normalized-spec",
        surface_fingerprint="surface", surface_complete=True,
        test_cases=[{"id": "checkout", "dependency_surfaces": ["/checkout"],
                     "dependencies_complete": True}],
        dependency_provenance=[{"test_id": "checkout", "surfaces": ["/checkout"], "complete": True}],
        dependencies_complete=True, plan_schema_version=2,
    )
    common = {
        "application_revision": app["revision"], "deployment_id": None,
        "plan_schema_version": 2,
    }
    assert store.latest_test_plan_candidate(
        app["id"], **common, request_spec="Check checkout",
    )["run_id"] == "plan-run"
    assert store.latest_test_plan_candidate(
        app["id"], **common, request_spec="Different request",
    ) is None
    assert store.latest_test_plan_candidate(
        app["id"], **{**common, "application_revision": app["revision"] + 1},
        request_spec="Check checkout",
    ) is None
