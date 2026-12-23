from __future__ import annotations

import pytest
from oculus.agents.explorer_crawler import DeterministicCrawler, _redact_known_secrets
from oculus.api import RunService
from oculus.graph.build import expand_auth_role_cases
from oculus.safety.budget import CredentialStore
from oculus_contracts.models import (
    AppGraph,
    AuthRole,
    AuthRoleOutcome,
    CreateRunRequest,
    TestCase,
)
from pydantic import ValidationError


def _role(name: str = "viewer") -> AuthRole:
    return AuthRole(
        id=name,
        username_credential=f"{name}_user",
        password_credential=f"{name}_password",
        username_locator="input[name=username]",
        password_locator="input[name=password]",
        submit_locator="button[type=submit]",
        authenticated_locator="text=Dashboard",
    )


def test_auth_roles_are_secret_references_and_validation_is_bounded():
    request = CreateRunRequest(
        url="https://example.test", spec="Check dashboard", auth_roles=[_role()],
    )
    payload = request.model_dump(mode="json")
    assert "password" not in payload["auth_roles"][0]
    assert payload["auth_roles"][0]["password_credential"] == "viewer_password"
    with pytest.raises(ValidationError, match="unique"):
        CreateRunRequest(url="https://example.test", spec="x", auth_roles=[_role(), _role()])
    with pytest.raises(ValidationError, match="cannot be combined"):
        CreateRunRequest(
            url="https://example.test", spec="x", auth_roles=[_role()],
            profiles=[{"id": "desktop", "browser": "chromium"}],
        )
    with pytest.raises(ValidationError, match="require a full scan"):
        CreateRunRequest(
            url="https://example.test", spec="x", auth_roles=[_role()], scan_mode="incremental",
        )


def test_auth_role_references_survive_queueing_without_secret_values(tmp_path):
    service = RunService(tmp_path)
    role = _role()
    started = service.start(
        CreateRunRequest(url="http://localhost:3100", spec="Check dashboard", auth_roles=[role]),
        "real",
    )
    job = service.store.claim_next_job("auth-role-test", lease_seconds=60)
    assert job is not None and job["run_id"] == started["run_id"]
    assert job["payload"]["auth_roles"] == [role.model_dump(mode="json")]
    assert "user-secret" not in str(job["payload"])
    assert "pass-secret" not in str(job["payload"])
    service.store.finish_job(job["run_id"], "auth-role-test", "failed", "test fixture cleanup")


def test_role_case_expansion_preserves_binding_and_isolates_role_ids():
    case = TestCase(id="login", journey="dashboard", description="Open dashboard")
    binding = {"test_case": case.model_dump(mode="json"), "verdict": "BOUND"}
    statuses = [
        AuthRoleOutcome(role_id="viewer", status="authenticated"),
        AuthRoleOutcome(role_id="editor", status="inconclusive", reason="login_failed"),
    ]
    cases, bindings = expand_auth_role_cases([case], [binding], statuses)
    assert [(item.id, item.auth_role_id) for item in cases] == [
        ("login--role-viewer", "viewer"), ("login--role-editor", "editor"),
    ]
    assert [item["test_case"]["auth_role_id"] for item in bindings or []] == ["viewer", "editor"]
    with pytest.raises(ValueError, match="400-case"):
        expand_auth_role_cases([case] * 101, None, statuses * 2)


class _FakeLocator:
    async def fill(self, _value: str, **_kwargs) -> None:
        return None

    async def click(self, **_kwargs) -> None:
        return None

    async def wait_for(self, **_kwargs) -> None:
        return None


class _FakePage:
    def locator(self, _selector: str) -> _FakeLocator:
        return _FakeLocator()

    async def goto(self, _url: str, **_kwargs) -> None:
        return None


class _FakeContext:
    def __init__(self, session_id: int) -> None:
        self.session_id = session_id

    async def route(self, *_args, **_kwargs) -> None:
        return None

    async def add_cookies(self, _cookies) -> None:
        return None

    async def storage_state(self) -> dict:
        return {"cookies": [{"name": "session", "value": f"session-{self.session_id}"}], "origins": []}


class _FakeSession:
    def __init__(self, session_id: int) -> None:
        self.context = _FakeContext(session_id)
        self.page = _FakePage()

    async def close(self) -> None:
        return None


class _FakeFactory:
    def __init__(self) -> None:
        self.sessions = 0

    async def new_context(self, *_args, **_kwargs):
        self.sessions += 1
        return _FakeSession(self.sessions), None


@pytest.mark.asyncio
async def test_role_authentication_uses_reference_and_keeps_storage_state_in_memory(tmp_path):
    factory = _FakeFactory()
    crawler = DeterministicCrawler(
        session_factory=factory, auth_roles=[_role()],
        credential_store=CredentialStore({"viewer_user": "user-secret", "viewer_password": "pass-secret"}),
        crawl_public=False,
    )
    captured: list[dict] = []

    async def capture(_factory, _url, *, authenticated, storage_state=None, auth_role_id=None):
        if authenticated:
            captured.append({"state": storage_state, "role": auth_role_id})

    crawler._crawl_context = capture
    status = await crawler._crawl_role(factory, "https://example.test", _role())
    assert status.status == "authenticated"
    assert captured[0]["role"] == "viewer"
    assert captured[0]["state"]["cookies"][0]["value"] == "session-1"
    assert crawler.role_storage_states["viewer"] == captured[0]["state"]
    assert not list(tmp_path.glob("*storage_state*"))


@pytest.mark.asyncio
async def test_each_role_gets_its_own_in_memory_browser_state():
    viewer, editor = _role("viewer"), _role("editor")
    factory = _FakeFactory()
    crawler = DeterministicCrawler(
        session_factory=factory, auth_roles=[viewer, editor],
        credential_store=CredentialStore({
            "viewer_user": "viewer-user", "viewer_password": "viewer-pass",
            "editor_user": "editor-user", "editor_password": "editor-pass",
        }),
        crawl_public=False,
    )

    async def no_crawl(*_args, **_kwargs):
        return None

    crawler._crawl_context = no_crawl
    assert (await crawler._crawl_role(factory, "https://example.test", viewer)).status == "authenticated"
    assert (await crawler._crawl_role(factory, "https://example.test", editor)).status == "authenticated"
    assert crawler.role_storage_states["viewer"] != crawler.role_storage_states["editor"]
    assert crawler.role_storage_states["viewer"]["cookies"][0]["value"] == "session-1"
    assert crawler.role_storage_states["editor"]["cookies"][0]["value"] == "session-2"


@pytest.mark.asyncio
async def test_missing_role_secret_is_inconclusive_without_leaking_value():
    crawler = DeterministicCrawler(
        session_factory=_FakeFactory(), auth_roles=[_role()],
        credential_store=CredentialStore(), crawl_public=False,
    )
    status = await crawler._crawl_role(_FakeFactory(), "https://example.test", _role())
    assert status.status == "inconclusive"
    assert status.reason == "credential_missing"
    assert "secret" not in status.model_dump_json().lower()


def test_graph_status_contract_remains_sanitized():
    graph = AppGraph(auth_role_status=[AuthRoleOutcome(
        role_id="viewer", status="inconclusive", reason="credential_missing",
    )])
    assert "pass-secret" not in graph.model_dump_json()


def test_graph_text_redaction_removes_credentials_before_persistence():
    sanitized = _redact_known_secrets({
        "snapshot": 'textbox "Email": viewer-secret@example.test',
        "elements": [{"name": "viewer-secret@example.test"}],
    }, ["viewer-secret@example.test"])
    assert "viewer-secret@example.test" not in str(sanitized)
    assert "<redacted>" in str(sanitized)
