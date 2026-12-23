from __future__ import annotations

import pytest
from oculus.api import RunService
from oculus.run_store import RunStore
from oculus_contracts.models import CreateRunRequest
from fastapi import HTTPException


def test_application_patch_only_advances_revision_for_effective_changes(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")

    unchanged = store.update_application(app["id"], {"name": "Shop"})
    assert unchanged["revision"] == 1

    updated = store.update_application(app["id"], {
        "name": "Shop staging", "critical_paths": ["/checkout", "/checkout"],
    })
    assert updated["name"] == "Shop staging"
    assert updated["critical_paths"] == ["/checkout"]
    assert updated["revision"] == 2
    assert store.update_application("missing", {"name": "Missing"}) is None


def test_deployment_record_is_immutable_and_idempotent(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    fields = {
        "deployment_key": "build-42",
        "target_url": "https://shop.example.test/",
        "environment": "staging",
        "source_revision": "abc123",
    }

    first = store.record_deployment(app["id"], **fields)
    retry = store.record_deployment(app["id"], **fields)
    assert first == retry
    assert store.get_application(app["id"])["current_deployment_id"] == first["id"]
    assert store.list_deployments(app["id"]) == [first]

    with pytest.raises(ValueError, match="different deployment data"):
        store.record_deployment(app["id"], **{**fields, "target_url": "https://other.example.test/"})


def test_run_keeps_deployment_identity(tmp_path):
    store = RunStore(tmp_path)
    app = store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    deployment = store.record_deployment(
        app["id"], deployment_key="build-43", target_url=app["url"], environment="staging",
    )

    store.create("run-43", app["url"], app["spec"], application_id=app["id"], deployment_id=deployment["id"])
    store.update("run-43", status="completed")
    store.record_surface_fingerprints("run-43", {"anonymous:/": "sha256:root"})

    assert store.get("run-43")["deployment_id"] == deployment["id"]
    assert store.latest_surface_deployment_id(app["id"]) == deployment["id"]


def test_source_map_manifest_requires_exact_registered_deployment(tmp_path):
    service = RunService(tmp_path)
    app = service.store.create_application("Shop", "https://shop.example.test/", "Check checkout")
    deployment = service.store.record_deployment(
        app["id"], deployment_key="build-44", target_url=app["url"], environment="staging",
        source_revision="abc123",
    )
    manifest = {
        "deployment_id": deployment["id"], "source_revision": "abc123",
        "entries": [{
            "bundle_file": "assets/app.js", "generated_line": 4,
            "source_file": "src/app.ts", "source_line": 8,
        }],
    }
    request = CreateRunRequest(
        url=app["url"], spec=app["spec"], application_id=app["id"],
        source_map_manifest=manifest,
    )
    started = service.start(request, "real")
    job = service.store.claim_next_job("source-map-test", lease_seconds=60)
    assert job is not None and job["run_id"] == started["run_id"]
    assert job["payload"]["deployment_source_revision"] == "abc123"
    service.store.finish_job(job["run_id"], "source-map-test", "failed", "test fixture cleanup")
    stale = CreateRunRequest(
        url=app["url"], spec=app["spec"], application_id=app["id"],
        source_map_manifest={**manifest, "source_revision": "older-revision"},
    )
    with pytest.raises(HTTPException, match="Source maps"):
        service.start(stale, "real")


def test_browser_extensions_cannot_be_requested_in_fixture_mode(tmp_path):
    service = RunService(tmp_path)
    request = CreateRunRequest(
        url="https://shop.example.test/", spec="Check offline feedback", fault_profiles=["offline"],
    )
    with pytest.raises(HTTPException, match="live browser pipeline"):
        service.start(request, "fixture")
