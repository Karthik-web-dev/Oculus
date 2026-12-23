from __future__ import annotations

import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import pytest
from oculus import api
from oculus.api import RunService
from oculus.config import validate_production_configuration
from oculus.webhooks import verify_deployment_signature
from fastapi.testclient import TestClient

SECRET = "test-webhook-secret-that-is-never-returned"


def _signed_headers(body: bytes, *, timestamp: int | None = None) -> dict[str, str]:
    timestamp_text = str(timestamp if timestamp is not None else int(time.time()))
    message = timestamp_text.encode("ascii") + b"." + body
    digest = hmac.new(SECRET.encode(), message, hashlib.sha256).hexdigest()
    return {"X-Oculus-Timestamp": timestamp_text, "X-Oculus-Signature": f"sha256={digest}"}


def _setup_api(monkeypatch, tmp_path, *, secret: str = SECRET, allowed_domains=()):
    monkeypatch.setattr(api, "settings", SimpleNamespace(
        artifact_dir=tmp_path, allowed_domains=allowed_domains, allow_private_targets=True,
        api_token="", deployment_webhook_secret=secret, deployment_webhook_skew_seconds=300,
    ))
    monkeypatch.setattr(api, "run_service", RunService(tmp_path))


def test_signature_uses_exact_bytes_and_rejects_stale_or_malformed_headers():
    body = b'{"deployment_key":"build-1"}'
    timestamp = 1_800_000_000
    headers = _signed_headers(body, timestamp=timestamp)
    assert verify_deployment_signature(
        SECRET, headers["X-Oculus-Timestamp"], headers["X-Oculus-Signature"], body,
        now=timestamp, max_skew_seconds=300,
    )
    assert not verify_deployment_signature(
        SECRET, headers["X-Oculus-Timestamp"], headers["X-Oculus-Signature"], body + b" ",
        now=timestamp, max_skew_seconds=300,
    )
    assert not verify_deployment_signature(
        SECRET, headers["X-Oculus-Timestamp"], headers["X-Oculus-Signature"], body,
        now=timestamp + 301, max_skew_seconds=300,
    )
    assert not verify_deployment_signature(SECRET, "not-a-time", "bad", body, now=timestamp)


def test_webhook_secret_missing_fails_closed(tmp_path, monkeypatch):
    _setup_api(monkeypatch, tmp_path, secret="")
    with TestClient(api.app) as client:
        response = client.post("/webhooks/deployments", content=b"{}")
    assert response.status_code == 503


def test_deployment_webhook_accepts_signature_and_replay_uses_same_trigger_key(tmp_path, monkeypatch):
    _setup_api(monkeypatch, tmp_path)
    starts = []
    with TestClient(api.app) as client:
        application = client.post("/applications", json={
            "name": "Webhook Shop", "url": "http://localhost:3100/", "spec": "Check checkout",
        }).json()
        def fake_start(request, mode, **kwargs):
            starts.append((request, mode, kwargs))
            return {"run_id": "same-run", "status": "queued"}

        monkeypatch.setattr(api.run_service, "start", fake_start)
        payload = {
            "application_id": application["id"], "deployment_key": "build-42",
            "target_url": application["url"], "environment": "staging", "source_revision": "abc123",
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers = _signed_headers(body)
        first = client.post("/webhooks/deployments", content=body, headers=headers)
        replay = client.post("/webhooks/deployments", content=body, headers=headers)
        assert first.status_code == 202
        assert replay.status_code == 202
        assert first.json()["run_id"] == replay.json()["run_id"] == "same-run"
        assert len(api.run_service.store.list_deployments(application["id"])) == 1
        assert len(starts) == 2
        assert starts[0][2]["trigger_key"] == starts[1][2]["trigger_key"]
        assert starts[0][2]["trigger_key"].startswith("deployment:")


@pytest.mark.parametrize("headers", [
    {},
    {"X-Oculus-Timestamp": "1700000000", "X-Oculus-Signature": "sha256=" + "0" * 64},
    _signed_headers(b'{"application_id":"missing","deployment_key":"x","target_url":"http://localhost/"}', timestamp=1),
])
def test_deployment_webhook_rejects_invalid_or_stale_signature(tmp_path, monkeypatch, headers):
    _setup_api(monkeypatch, tmp_path)
    body = b'{"application_id":"missing","deployment_key":"x","target_url":"http://localhost/"}'
    with TestClient(api.app) as client:
        response = client.post("/webhooks/deployments", content=body, headers=headers)
    assert response.status_code == 401


def test_deployment_webhook_rejects_malformed_oversized_and_unknown_application(tmp_path, monkeypatch):
    _setup_api(monkeypatch, tmp_path)
    malformed = b"{"
    with TestClient(api.app) as client:
        invalid = client.post("/webhooks/deployments", content=malformed, headers=_signed_headers(malformed))
        oversized = b"{" + (b" " * (32 * 1024))
        too_large = client.post("/webhooks/deployments", content=oversized, headers=_signed_headers(oversized))
        unknown_body = json.dumps({
            "application_id": "missing", "deployment_key": "build-1", "target_url": "http://localhost/",
        }).encode()
        unknown = client.post("/webhooks/deployments", content=unknown_body, headers=_signed_headers(unknown_body))
    assert invalid.status_code == 400
    assert too_large.status_code == 413
    assert unknown.status_code == 404


def test_deployment_webhook_rejects_target_outside_registered_application(tmp_path, monkeypatch):
    _setup_api(monkeypatch, tmp_path)
    with TestClient(api.app) as client:
        application = client.post("/applications", json={
            "name": "Webhook Shop", "url": "http://localhost:3100/", "spec": "Check checkout",
        }).json()
        body = json.dumps({
            "application_id": application["id"], "deployment_key": "bad-build",
            "target_url": "http://localhost:3200/", "environment": "staging",
        }).encode()
        response = client.post("/webhooks/deployments", content=body, headers=_signed_headers(body))
    assert response.status_code == 400
    assert not api.run_service.store.list_deployments(application["id"])


def test_production_requires_long_api_token():
    config = SimpleNamespace(
        deployment_mode="production", api_token="short-token",
        database_url="postgresql+psycopg://oculus:test@localhost/oculus", allow_private_targets=False,
    )
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        validate_production_configuration(config)
