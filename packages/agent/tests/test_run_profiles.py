from __future__ import annotations

import pytest
from oculus.api import RunService
from oculus.browser.session import BrowserSessionFactory
from oculus.evidence.recorder import EvidenceRecorder
from oculus.graph.build import expand_profile_cases
from oculus.safety.guard import ActionGuard
from oculus_contracts.artifacts import RunArtifactLayout
from oculus_contracts.models import CreateRunRequest, RunProfile, Step, TestCase
from pydantic import ValidationError


def test_profiles_validate_bounds_engines_and_unique_ids():
    profile = RunProfile(id="mobile", browser="chromium", device_preset="Pixel 7")
    request = CreateRunRequest(url="https://example.test", spec="Check the app", profiles=[profile])
    assert request.profiles[0].id == "mobile"
    assert request.model_dump(mode="json")["profiles"][0]["browser"] == "chromium"

    with pytest.raises(ValidationError):
        RunProfile(id="too-small", browser="chromium", viewport={"width": 200, "height": 200})
    with pytest.raises(ValidationError):
        RunProfile(id="mixed", browser="webkit", device_preset="Pixel 7")
    with pytest.raises(ValidationError):
        CreateRunRequest(
            url="https://example.test", spec="Check the app",
            profiles=[
                RunProfile(id="same", browser="chromium"),
                RunProfile(id="same", browser="firefox"),
            ],
        )
    with pytest.raises(ValidationError):
        CreateRunRequest(
            url="https://example.test", spec="Check the app", scan_mode="incremental",
            profiles=[RunProfile(id="desktop", browser="chromium")],
        )
    with pytest.raises(ValidationError):
        CreateRunRequest(
            url="https://example.test", spec="Check the app",
            profiles=[RunProfile(id=f"p{index}", browser="chromium") for index in range(5)],
        )


def test_profile_expansion_clones_cases_bindings_and_stable_ids():
    case = TestCase(id="login", journey="login", description="Open login page")
    bindings = [{"test_case": case.model_dump(mode="json"), "verdict": "BOUND", "reason": ""}]
    profiles = [
        RunProfile(id="desktop", browser="chromium", viewport={"width": 1280, "height": 720}),
        RunProfile(id="mobile", browser="webkit", device_preset="iPhone 13"),
    ]
    expanded, expanded_bindings = expand_profile_cases(
        [case], bindings, [profile.model_dump(mode="json") for profile in profiles],
    )
    assert [item.id for item in expanded] == ["login--profile-desktop", "login--profile-mobile"]
    assert [item.profile_id for item in expanded] == ["desktop", "mobile"]
    assert [item["test_case"]["profile_id"] for item in expanded_bindings] == ["desktop", "mobile"]
    assert case.profile_id is None


def test_profile_expansion_fails_before_unbounded_case_growth():
    cases = [TestCase(id=f"tc-{index}", journey="journey", description="case") for index in range(101)]
    profiles = [
        RunProfile(id="a", browser="chromium"),
        RunProfile(id="b", browser="firefox"),
        RunProfile(id="c", browser="webkit"),
        RunProfile(id="d", browser="chromium"),
    ]
    with pytest.raises(ValueError, match="400-case"):
        expand_profile_cases(cases, None, [profile.model_dump(mode="json") for profile in profiles])


def test_fault_campaign_profiles_are_explicit_and_guarded():
    request = CreateRunRequest(
        url="https://example.test", spec="offline behavior", fault_profiles=["offline"],
    )
    assert request.fault_profiles == ["offline"]
    guard = ActionGuard(target_url="https://example.test")
    assert not guard.check(Step(action="set_offline", value="true")).allowed
    offline_guard = ActionGuard(target_url="https://example.test", fault_profiles=["offline"])
    assert offline_guard.check(Step(action="set_offline", value="true")).allowed
    assert offline_guard.check(Step(action="set_offline", value="false")).allowed
    assert not guard.check(Step(action="set_offline", value="false")).allowed
    assert not offline_guard.check(Step(action="throttle_network", value="3g")).allowed
    slow_guard = ActionGuard(target_url="https://example.test", fault_profiles=["3g"])
    assert slow_guard.check(Step(action="throttle_network", value="3g")).allowed
    assert not slow_guard.check(Step(action="throttle_network", value="wifi")).allowed
    race = Step(action="assert_double_submit", locator="role=button[name=Submit]")
    assert not ActionGuard(target_url="https://example.test", fault_profiles=["race"]).check(race).allowed
    race_guard = ActionGuard(
        target_url="https://example.test", fault_profiles=["race"], fault_disposable_state=True,
    )
    assert race_guard.check(race).allowed
    for _ in range(race_guard.max_fault_actions_per_run - 1):
        assert race_guard.check(race).allowed
    assert not race_guard.check(race).allowed
    with pytest.raises(ValidationError, match="disposable test state"):
        CreateRunRequest(url="https://example.test", spec="x", fault_profiles=["race"])
    CreateRunRequest(
        url="https://example.test", spec="x", fault_profiles=["race"], fault_disposable_state=True,
    )
    with pytest.raises(ValidationError):
        CreateRunRequest(
            url="https://example.test", spec="x", fault_profiles=["offline", "offline"],
        )


def test_profile_matrix_survives_durable_queue_serialization(tmp_path):
    profile = RunProfile(id="desktop", browser="chromium", viewport={"width": 1440, "height": 900})
    service = RunService(tmp_path)
    started = service.start(
        CreateRunRequest(url="http://localhost:3100", spec="Check the app", profiles=[profile]), "real",
    )
    job = service.store.claim_next_job("profile-test", lease_seconds=60)
    assert job is not None and job["run_id"] == started["run_id"]
    assert job["payload"]["profiles"] == [profile.model_dump(mode="json")]
    service.store.finish_job(job["run_id"], "profile-test", "failed", "test fixture cleanup")


def test_fault_authorization_survives_durable_queue_serialization(tmp_path):
    service = RunService(tmp_path)
    started = service.start(
        CreateRunRequest(
            url="http://localhost:3100", spec="Check duplicate submit",
            fault_profiles=["race"], fault_disposable_state=True,
        ),
        "real",
    )
    job = service.store.claim_next_job("fault-profile-test", lease_seconds=60)
    assert job is not None and job["run_id"] == started["run_id"]
    assert job["payload"]["fault_profiles"] == ["race"]
    assert job["payload"]["fault_disposable_state"] is True
    service.store.finish_job(job["run_id"], "fault-profile-test", "failed", "test fixture cleanup")


async def test_browser_profile_applies_device_and_records_engine_version(tmp_path):
    async with BrowserSessionFactory(artifact_dir=tmp_path) as factory:
        session, _ = await factory.new_context("chromium", device_preset="Pixel 7")
        try:
            assert session.browser_type == "chromium"
            assert session.browser_version
            await session.page.set_content('<meta name="viewport" content="width=device-width, initial-scale=1">')
            profile = await session.page.evaluate("() => ({width: innerWidth, height: innerHeight, touch: navigator.maxTouchPoints > 0})")
            assert profile == {"width": 412, "height": 839, "touch": True}
            recorder = EvidenceRecorder(
                session, RunArtifactLayout(tmp_path / "runs", "profile-run").initialize(),
                "profile-case", [], profile_id="mobile", device_preset="Pixel 7",
            )
            evidence = await recorder.finish(actual="profile captured")
            assert evidence.profile_id == "mobile"
            assert evidence.browser_engine == "chromium"
            assert evidence.browser_version == session.browser_version
            assert evidence.viewport == {"width": 412, "height": 839}
            assert evidence.device_preset == "Pixel 7"
        finally:
            await session.close()
