"""Live runs cap the playbook's cases. The cap must trim extra targets, never whole checks."""

from __future__ import annotations

import dataclasses

import oculus.config
from oculus.supervisor.live_components import LivePlaybook
from oculus_contracts.models import Spec, TestCase


def _case(check_id: str, n: int) -> TestCase:
    return TestCase(id=f"playbook-{check_id}-element-{n:010x}", journey=check_id, description=check_id,
                    steps=[], expected="ok", source="playbook")


def _select(monkeypatch, checks: dict[str, int], cap: int, *, fault_profiles=()) -> list[str]:
    cases = [_case(check_id, n) for check_id, count in checks.items() for n in range(count)]
    monkeypatch.setattr("oculus.spec.playbook.generate", lambda spec, elements: cases)
    monkeypatch.setattr(oculus.config, "settings", dataclasses.replace(
        oculus.config.settings, playbook_max_cases=cap, playbook_max_targets_per_check=2))
    return [case.id.removeprefix("playbook-").rsplit("-element-", 1)[0]
            for case in LivePlaybook(fault_profiles=fault_profiles).generate(
                Spec(description="test the site"))]


def test_every_check_runs_once_before_any_runs_twice(monkeypatch):
    checks = {f"list-check-{letter}": 2 for letter in "abcdefgh"}
    selected = _select(monkeypatch, checks, cap=10)
    assert set(selected) == set(checks), "a capped run must still run every check once"
    assert selected[:8] == sorted(checks)


def test_priority_checks_come_first_in_each_round(monkeypatch):
    selected = _select(monkeypatch, {"zz-new-check": 2, "list-broken-images": 2}, cap=4)
    assert selected == ["list-broken-images", "zz-new-check", "list-broken-images", "zz-new-check"]


def test_rewritten_network_and_keyboard_checks_run_live(monkeypatch):
    checks = {"form-throttled-network": 1, "form-offline-toggle": 1, "form-keyboard-submit": 1,
              "form-max-length-10000": 1}
    assert set(_select(monkeypatch, checks, cap=10, fault_profiles=("offline", "3g"))) == {
        "form-throttled-network", "form-offline-toggle", "form-keyboard-submit"}


def test_fault_campaign_checks_are_omitted_without_explicit_profiles(monkeypatch):
    checks = {"form-throttled-network": 1, "form-offline-toggle": 1, "form-keyboard-submit": 1}
    assert _select(monkeypatch, checks, cap=10) == ["form-keyboard-submit"]
