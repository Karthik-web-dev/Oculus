from __future__ import annotations

import json
from pathlib import Path

import pytest
from oculus import config as oculus_config
from oculus.graph.build import PHASES, run_supervisor
from oculus.stubs import GoldenFixtures, build_demo_registry
from oculus_contracts.artifacts import RunArtifactLayout
from oculus_contracts.models import Evidence, Step, TestCase, TestResult


class _CountedParser:
    def __init__(self, delegate) -> None:
        self.delegate = delegate
        self.calls = 0

    def parse(self, description):
        self.calls += 1
        return self.delegate.parse(description)


class _FailOnceExporter:
    def __init__(self, delegate) -> None:
        self.delegate = delegate
        self.calls = 0

    def export(self, test_cases, destination):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("simulated interruption during export")
        return self.delegate.export(test_cases, destination)


def _fixture_components(output: Path, run_id: str, *, fail_export_once: bool = False):
    layout = RunArtifactLayout(output / "runs", run_id).initialize()
    fixtures = GoldenFixtures()
    components = build_demo_registry(fixtures, layout).build()
    parser = _CountedParser(components["spec_parser"])
    exporter = _FailOnceExporter(components["exporter"]) if fail_export_once else components["exporter"]
    components["spec_parser"] = parser
    components["exporter"] = exporter
    return layout, components, parser, exporter, fixtures


def test_fixture_graph_runs_each_role_and_writes_full_event_trace(tmp_path):
    run_id = "fixture-graph"
    layout, components, _parser, _exporter, fixtures = _fixture_components(tmp_path, run_id)

    result = run_supervisor(
        components,
        target_url="http://localhost:3100",
        spec_description=fixtures.spec.description,
        output_dir=tmp_path,
        run_id=run_id,
    )

    events = [json.loads(line) for line in layout.events_path.read_text(encoding="utf-8").splitlines()]
    active_phases = {event["payload"]["phase"] for event in events if event["type"] == "agent_active"}
    completed_phases = {
        event["payload"]["phase"]
        for event in events
        if event["type"] == "phase_changed" and event["payload"].get("status") == "completed"
    }
    assert active_phases == {phase for phase, _role in PHASES}
    assert completed_phases == {phase for phase, _role in PHASES}
    assert events[0]["type"] == "run_started"
    assert events[-1]["type"] == "run_completed"
    assert result["state"].complete
    assert result["state"].test_results
    assert result["exports"]
    assert json.loads(layout.state_path.read_text(encoding="utf-8"))["complete"] is True
    # The dashboard's report cards read each bug's gate and Red Team results from these.
    gates = json.loads((layout.reports_dir / "gate_results.json").read_text(encoding="utf-8"))
    verifications = json.loads((layout.reports_dir / "verification_results.json").read_text(encoding="utf-8"))
    assert gates and verifications
    assert {item["finding_id"] for item in gates} == {item["finding_id"] for item in verifications}


def test_adaptive_cases_run_once_after_normal_pass_and_reach_final_state(tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(oculus_config, "settings", replace(
        oculus_config.settings, adaptive_cases_enabled=True, adaptive_max_cases=2,
    ))
    run_id = "adaptive-graph"
    layout, components, _parser, _exporter, fixtures = _fixture_components(tmp_path, run_id)
    adaptive_case = TestCase(
        id="adaptive-graph-case", journey="adaptive route", description="Check the discovered route.",
        expected="The route is reachable.", source="playbook",
        steps=[Step(action="goto", value="http://localhost:3100/new-route"), Step(action="assert", value="Ready")],
    )
    components["playbook"].adapt = lambda **_kwargs: [adaptive_case]
    assert oculus_config.settings.adaptive_cases_enabled is True
    assert callable(components["playbook"].adapt)
    normal_tester = components["tester"]

    class AdaptiveTester:
        def run(self, cases, target_url):
            results = normal_tester.run(cases, target_url)
            results.extend(TestResult(
                test_id=case.id, verdict="PASS", duration_ms=1,
                evidence=Evidence(steps=case.steps, expected=case.expected, actual="Route is ready."),
            ) for case in cases if case.id == adaptive_case.id)
            return results

    components["tester"] = AdaptiveTester()
    result = run_supervisor(
        components, target_url="http://localhost:3100", spec_description=fixtures.spec.description,
        output_dir=tmp_path, run_id=run_id,
    )

    assert result["adaptive_summary"] == {"added": 1, "round": 1}
    assert adaptive_case.id in {case.id for case in result["state"].test_cases}
    assert adaptive_case.id in {item.test_id for item in result["state"].test_results}
    assert json.loads((layout.run_dir / "adaptive_test_cases.json").read_text())[0]["id"] == adaptive_case.id
    events = [json.loads(line) for line in layout.events_path.read_text(encoding="utf-8").splitlines()]
    assert sum(event.get("payload", {}).get("kind") == "adaptive_cases_added" for event in events) == 1
    assert sum(event["type"] == "agent_active" and event.get("payload", {}).get("phase") == "adaptive"
               for event in events) == 2


def test_adaptive_model_failure_keeps_standard_run_results(tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(oculus_config, "settings", replace(
        oculus_config.settings, adaptive_cases_enabled=True, adaptive_max_cases=2,
    ))
    run_id = "adaptive-model-failure"
    _layout, components, _parser, _exporter, fixtures = _fixture_components(tmp_path, run_id)

    def fail_adaptation(**_kwargs):
        raise RuntimeError("model unavailable")

    components["playbook"].adapt = fail_adaptation
    result = run_supervisor(
        components, target_url="http://localhost:3100", spec_description=fixtures.spec.description,
        output_dir=tmp_path, run_id=run_id,
    )
    assert result["state"].complete
    assert result["state"].test_results
    assert result["adaptive_summary"] == {"added": 0, "round": 1}


def test_resume_continues_from_last_sqlite_checkpoint_without_repeating_phases(tmp_path):
    run_id = "resume-graph"
    layout, components, parser, exporter, fixtures = _fixture_components(
        tmp_path, run_id, fail_export_once=True,
    )
    args = {
        "target_url": "http://localhost:3100",
        "spec_description": fixtures.spec.description,
        "output_dir": tmp_path,
        "run_id": run_id,
    }

    with pytest.raises(RuntimeError, match="simulated interruption"):
        run_supervisor(components, **args)
    assert parser.calls == 1
    assert exporter.calls == 1

    result = run_supervisor(components, **args, resume=True)

    assert parser.calls == 1
    assert exporter.calls == 2
    assert result["state"].complete
    events = [json.loads(line) for line in layout.events_path.read_text(encoding="utf-8").splitlines()]
    assert sum(event["type"] == "run_completed" for event in events) == 1
    assert any(event["type"] == "error" for event in events)


def test_compatible_cached_plan_skips_generation_but_still_binds_and_executes(tmp_path):
    from oculus.incremental import (
        TEST_PLAN_SCHEMA_VERSION,
        fingerprint_surfaces,
        spec_fingerprint,
        surface_set_fingerprint,
    )
    from oculus_contracts.models import AppGraph, AppGraphNode, TestCase

    first_id = "plan-source"
    first_layout, first_components, _parser, _exporter, fixtures = _fixture_components(tmp_path, first_id)

    class StaticExplorer:
        def __init__(self, delegate):
            self.delegate = delegate
            self.action_events = []

        def set_spec(self, _spec):
            set_spec = getattr(self.delegate, "set_spec", None)
            if callable(set_spec):
                set_spec(_spec)

        def explore(self, target_url):
            _graph, elements = self.delegate.explore(target_url)
            graph = AppGraph(nodes=[AppGraphNode(
                id="root", url="http://localhost:3100/", signature="root-surface",
            )])
            return graph, elements

    first_components["explorer"] = StaticExplorer(first_components["explorer"])
    first = run_supervisor(
        first_components, target_url="http://localhost:3100", spec_description=fixtures.spec.description,
        output_dir=tmp_path, run_id=first_id,
    )
    candidate_cases = json.loads((first_layout.run_dir / "generated_test_cases.json").read_text(encoding="utf-8"))
    graph = first["state"].app_graph
    fingerprints, unknown = fingerprint_surfaces(graph.nodes)
    assert fingerprints and not unknown and candidate_cases
    for case in candidate_cases:
        case["dependency_surfaces"] = list(fingerprints)[:1]
        case["dependencies_complete"] = True
    candidate = {
        "run_id": first_id,
        "application_id": "app-cache-test",
        "application_revision": 1,
        "deployment_id": None,
        "spec_fingerprint": spec_fingerprint(first["state"].spec.model_dump(mode="json")),
        "surface_fingerprint": surface_set_fingerprint(fingerprints, unknown),
        "surface_complete": True,
        "dependencies_complete": True,
        "plan_schema_version": TEST_PLAN_SCHEMA_VERSION,
        "test_cases": candidate_cases,
        "dependency_provenance": [{
            "test_id": case["id"], "surfaces": case["dependency_surfaces"], "complete": True,
        } for case in candidate_cases],
    }

    class CountingPlaybook:
        def __init__(self, delegate):
            self.delegate = delegate
            self.calls = 0

        def set_elements(self, elements):
            set_elements = getattr(self.delegate, "set_elements", None)
            if callable(set_elements):
                set_elements(elements)

        def generate(self, spec):
            self.calls += 1
            return self.delegate.generate(spec)

    class CountingBinder:
        def __init__(self, delegate):
            self.delegate = delegate
            self.calls = 0

        def bind(self, cases, elements):
            self.calls += 1
            return self.delegate.bind(cases, elements)

    second_id = "plan-reuse"
    second_layout, second_components, _parser, _exporter, _fixtures = _fixture_components(tmp_path, second_id)
    second_components["explorer"] = StaticExplorer(second_components["explorer"])
    playbook = CountingPlaybook(second_components["playbook"])
    second_components["playbook"] = playbook
    binder = CountingBinder(second_components["binder"])
    second_components["binder"] = binder
    second = run_supervisor(
        second_components, target_url="http://localhost:3100", spec_description=fixtures.spec.description,
        output_dir=tmp_path, run_id=second_id, application_id="app-cache-test", application_revision=1,
        reusable_test_plan=candidate,
    )

    assert playbook.calls == 0
    assert binder.calls == 1
    assert second["state"].metrics["test_plan_reused"] is True
    assert second["state"].test_results
    assert json.loads(second_layout.state_path.read_text(encoding="utf-8"))["metrics"]["journeys"] > 0

    third_id = "plan-stale"
    _third_layout, third_components, _parser, _exporter, _fixtures = _fixture_components(tmp_path, third_id)
    third_components["explorer"] = StaticExplorer(third_components["explorer"])
    stale_playbook = CountingPlaybook(third_components["playbook"])
    third_components["playbook"] = stale_playbook
    stale_candidate = {**candidate, "surface_fingerprint": "stale-surface"}
    third = run_supervisor(
        third_components, target_url="http://localhost:3100", spec_description=fixtures.spec.description,
        output_dir=tmp_path, run_id=third_id, application_id="app-cache-test", application_revision=1,
        reusable_test_plan=stale_candidate,
    )
    assert stale_playbook.calls == 1
    assert third["state"].metrics["test_plan_reused"] is False
    assert third["state"].test_results

    fourth_id = "plan-explicit-journey"
    _fourth_layout, fourth_components, _parser, _exporter, _fixtures = _fixture_components(tmp_path, fourth_id)
    fourth_components["explorer"] = StaticExplorer(fourth_components["explorer"])
    explicit_playbook = CountingPlaybook(fourth_components["playbook"])
    fourth_components["playbook"] = explicit_playbook
    fourth = run_supervisor(
        fourth_components, target_url="http://localhost:3100", spec_description=fixtures.spec.description,
        output_dir=tmp_path, run_id=fourth_id, application_id="app-cache-test", application_revision=1,
        reusable_test_plan=candidate,
        journeys=[TestCase.model_validate(candidate_cases[0])],
    )
    assert explicit_playbook.calls == 1
    assert fourth["state"].metrics["test_plan_reused"] is False

