"""LangGraph orchestration for the contract-defined QA roles.

Phases run in order; the test phase fans out to parallel workers with LangGraph ``Send``
(D-06), and their results merge through append-only reducers.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Any, TypedDict
from uuid import uuid4

from oculus_contracts.artifacts import RunArtifactLayout
from oculus_contracts.models import (
    AppGraph,
    BugReport,
    ElementCatalogEntry,
    Evidence,
    Finding,
    GateResult,
    QAState,
    RunEvent,
    Spec,
    TestCase,
    TestResult,
    VerificationResult,
)

from oculus.spec.grounding import split_grounded


def _attach_other_screencasts(reports: list[BugReport], findings: list[Finding],
                              evidence: dict[str, Evidence]) -> list[BugReport]:
    """Merge reports of the same bug and attach one screencast from each other test that hit it."""
    from oculus.reporter.deduplicator import deduplicate_findings
    from oculus.reporter.document import merge_reports

    by_member: dict[str, list[Finding]] = {}
    for group in deduplicate_findings(findings, evidence):
        for item in group:
            by_member.setdefault(item.id, group)
    out = []
    for report in reports:
        group = by_member.get(report.evidence.finding_id or "", [])
        seen = {report.replay_ref.path} if report.replay_ref else set()
        extra = []
        for item in group:
            ref = item.replay_ref
            if ref is not None and ref.path not in seen:
                seen.add(ref.path)
                extra.append(ref)
        out.append(report.model_copy(update={"also_seen": extra}) if extra else report)
    return merge_reports(out)


PHASES = (
    ("parse_spec", "spec_parser"),
    ("explore", "explorer"),
    ("generate_tests", "playbook"),
    ("bind", "binder"),
    ("select", "selector"),
    ("test", "tester"),
    ("adaptive", "playbook"),
    ("oracles", "oracle"),
    ("gate", "gate"),
    ("red_team", "red_team"),
    ("dedupe", "deduplicator"),
    ("report", "reporter"),
    ("export", "exporter"),
)

# Every persisted state field has exactly one phase owner. This mirrors the
# single-writer contract in issues.md §2.6 and prevents later graph expansion
# from silently allowing two phases to overwrite one another.
STATE_WRITERS = {
    "spec": "parse_spec",
    "app_graph": "explore",
    "discovered_elements": "explore",
    "generated_test_cases": "generate_tests",
    "plan_reuse": "generate_tests",
    "test_cases": "bind",
    "binding_results": "bind",
    "surface_fingerprints": "select",
    "surface_changes": "select",
    "test_selection": "select",
    "incremental_analysis": "select",
    "test_results": "test",
    "test_worker_timings": "test",
    "adaptive_cases": "adaptive",
    "adaptive_round": "adaptive",
    "adaptive_summary": "adaptive",
    "findings": "oracles",
    "evidence_by_finding": "oracles",
    "gates": "gate",
    "gated_evidence_by_finding": "gate",
    "accepted_finding_ids": "gate",
    "rejected_finding_ids": "gate",
    "verifications": "red_team",
    "verified_finding_ids": "red_team",
    "deduplicated_findings": "dedupe",
    "bugs_found": "report",
    "exports": "export",
}


def _merge_unique(key: str):
    """Append-only reducer: parallel workers each add their own items, never overwrite.

    Items whose ``key`` is already present are dropped, so a worker re-run on resume
    cannot duplicate results.
    """
    def merge(left: list[dict[str, Any]] | None, right: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        merged = list(left or [])
        seen = {item[key] for item in merged}
        for item in right or []:
            if item[key] not in seen:
                seen.add(item[key])
                merged.append(item)
        return merged

    merge.__name__ = f"merge_unique_by_{key}"
    return merge


def _case_cost(case: dict[str, Any]) -> int:
    """Rough execution cost of a case, for balancing shards: one navigation plus its steps."""
    return 1 + len(case.get("steps") or [])


def plan_shards(cases: list[dict[str, Any]], workers: int) -> list[list[dict[str, Any]]]:
    """Split cases across at most ``workers`` shards, longest first onto the lightest shard.

    Deterministic for a given case list, so a resumed run re-creates the same shards.
    """
    count = max(1, min(workers, len(cases)))
    shards: list[list[dict[str, Any]]] = [[] for _ in range(count)]
    loads = [0] * count
    for case in sorted(cases, key=_case_cost, reverse=True):  # stable: ties keep plan order
        lightest = loads.index(min(loads))
        shards[lightest].append(case)
        loads[lightest] += _case_cost(case)
    return shards


def expand_profile_cases(
    cases: list[TestCase], binding_results: list[Any] | None, profiles: list[dict[str, Any]],
) -> tuple[list[TestCase], list[dict[str, Any]] | None]:
    """Clone bound cases into a small, stable browser-profile matrix."""
    from oculus_contracts.models import RunProfile

    profile_models = [RunProfile.model_validate(item) for item in profiles]
    if not profile_models:
        return cases, None if binding_results is None else [
            item if isinstance(item, dict) else item.model_dump(mode="json") for item in binding_results
        ]
    if len(cases) * len(profile_models) > 400:
        raise ValueError("Profile matrix exceeds the 400-case run limit")
    bindings_by_id = {
        item.get("test_case", {}).get("id"): item
        for item in (
            [value if isinstance(value, dict) else value.model_dump(mode="json") for value in binding_results]
            if binding_results is not None else []
        )
        if isinstance(item, dict)
    }
    expanded_cases: list[TestCase] = []
    expanded_bindings: list[dict[str, Any]] = []
    for profile in profile_models:
        for case in cases:
            profiled = case.model_copy(update={
                "id": f"{case.id}--profile-{profile.id}",
                "profile_id": profile.id,
                "browser": profile.browser,
                "viewport": profile.viewport,
                "device_preset": profile.device_preset,
            })
            expanded_cases.append(profiled)
            if case.id in bindings_by_id:
                binding = dict(bindings_by_id[case.id])
                binding["test_case"] = profiled.model_dump(mode="json")
                expanded_bindings.append(binding)
    return expanded_cases, expanded_bindings if binding_results is not None else None


def expand_auth_role_cases(
    cases: list[TestCase], binding_results: list[Any] | None, role_statuses: list[Any],
) -> tuple[list[TestCase], list[dict[str, Any]] | None]:
    """Give each configured role an isolated copy of each bound case."""
    if not role_statuses:
        return cases, None if binding_results is None else [
            item if isinstance(item, dict) else item.model_dump(mode="json") for item in binding_results
        ]
    if len(cases) * len(role_statuses) > 400:
        raise ValueError("Authentication role matrix exceeds the 400-case run limit")
    normalized_bindings = [
        value if isinstance(value, dict) else value.model_dump(mode="json")
        for value in (binding_results or [])
    ]
    bindings_by_id = {
        item.get("test_case", {}).get("id"): item for item in normalized_bindings
        if isinstance(item, dict)
    }
    expanded_cases: list[TestCase] = []
    expanded_bindings: list[dict[str, Any]] = []
    for role in role_statuses:
        role_id = role.role_id if hasattr(role, "role_id") else role["role_id"]
        for case in cases:
            role_case = case.model_copy(update={
                "id": f"{case.id}--role-{role_id}",
                "auth_role_id": role_id,
            })
            expanded_cases.append(role_case)
            binding = bindings_by_id.get(case.id)
            if binding is not None:
                expanded_binding = dict(binding)
                expanded_binding["test_case"] = role_case.model_dump(mode="json")
                expanded_bindings.append(expanded_binding)
    return expanded_cases, expanded_bindings if binding_results is not None else None


class SupervisorState(TypedDict, total=False):
    """JSON-serializable graph state; each phase owns its result fields."""

    run_id: str
    target_url: str
    spec_description: str
    output_dir: str
    explicit_journeys: list[dict[str, Any]]
    scan_mode: str
    run_profiles: list[dict[str, Any]]
    deployment_id: str | None
    previous_deployment_id: str | None
    application_id: str | None
    application_revision: int
    reusable_test_plan: dict[str, Any]
    reusable_test_plan_cache_key: str
    previous_surface_fingerprints: dict[str, str]
    surface_fingerprints: dict[str, str]
    surface_changes: dict[str, list[str]]
    test_selection: list[dict[str, Any]]
    incremental_analysis: dict[str, Any]
    spec: dict[str, Any]
    app_graph: dict[str, Any]
    discovered_elements: list[dict[str, Any]]
    generated_test_cases: list[dict[str, Any]]
    plan_reuse: dict[str, Any]
    test_cases: list[dict[str, Any]]
    binding_results: list[dict[str, Any]]
    # Written by every parallel test worker, merged by test id.
    test_results: Annotated[list[dict[str, Any]], _merge_unique("test_id")]
    test_worker_timings: Annotated[list[dict[str, Any]], _merge_unique("worker_id")]
    adaptive_cases: list[dict[str, Any]]
    adaptive_round: int
    adaptive_summary: dict[str, Any]
    findings: list[dict[str, Any]]
    deduplicated_findings: list[dict[str, Any]]
    evidence_by_finding: dict[str, dict[str, Any]]
    gated_evidence_by_finding: dict[str, dict[str, Any]]
    gates: list[dict[str, Any]]
    accepted_finding_ids: list[str]
    rejected_finding_ids: list[str]
    verifications: list[dict[str, Any]]
    verified_finding_ids: list[str]
    bugs_found: list[dict[str, Any]]
    exports: list[str]
    # Inputs of one parallel test worker (its Send payload); never written to the state.
    worker_id: int
    worker_count: int
    shard: list[dict[str, Any]]


def build_supervisor_graph(components: Mapping[str, Any], layout: RunArtifactLayout, *, checkpointer=None,
                           test_workers: int | None = None):
    """Build the single-writer graph around role Protocol instances.

    The registry is resolved before graph construction. A graph therefore has a
    stable component set for its lifetime, while each state field is written by
    exactly one phase as specified by the QAState ownership table. The test phase
    runs as ``test_workers`` parallel workers (default ``OCULUS_TEST_CONCURRENCY``);
    1 runs every case in one worker, in order.
    """
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Send

    if test_workers is None:
        from oculus.config import settings

        test_workers = settings.test_concurrency
    if test_workers < 1:
        raise ValueError("test_workers must be at least 1")

    required = {role for _, role in PHASES if role not in {"deduplicator", "selector"}} | {"event_bus"}
    missing = required - components.keys()
    if missing:
        raise ValueError(f"Missing graph component(s): {', '.join(sorted(missing))}")

    def emit(state: SupervisorState, event_type: str, *, agent: str, payload: dict[str, Any]) -> None:
        event = RunEvent(
            id=uuid4().hex,
            run_id=state["run_id"],
            agent=agent,
            correlation_id=state["run_id"],
            type=event_type,
            payload=payload,
        )
        components["event_bus"].emit(event)

    def phase_node(phase: str, role: str, operation):
        def invoke(state: SupervisorState) -> dict[str, Any]:
            from oculus.cancellation import raise_if_cancelled
            from oculus.safety.budget import get_run_budget

            raise_if_cancelled(layout.run_dir.name)
            budget = get_run_budget(state["run_id"])
            if budget is not None:
                budget.check(phase=phase)
            worker = {"worker": state["worker_id"], "workers": state["worker_count"]} if "worker_id" in state else {}
            emit(state, "phase_changed", agent="supervisor", payload={"phase": phase, **worker})
            emit(state, "agent_active", agent=role, payload={"agent": role, "phase": phase, **worker})
            updates = operation(state)
            unexpected = {
                key for key in updates
                if key not in STATE_WRITERS or STATE_WRITERS[key] != phase
            }
            if unexpected:
                raise RuntimeError(
                    f"Phase {phase!r} attempted to write state outside its ownership: "
                    f"{', '.join(sorted(unexpected))}"
                )
            emit(state, "phase_changed", agent="supervisor",
                 payload={"phase": phase, "status": "completed", **worker})
            return updates

        return invoke

    def parse(state: SupervisorState) -> dict[str, Any]:
        spec = components["spec_parser"].parse(state["spec_description"])
        if state.get("explicit_journeys"):
            spec = spec.model_copy(update={
                "journeys": [TestCase.model_validate(item) for item in state["explicit_journeys"]],
            })
        return {"spec": spec.model_dump(mode="json")}

    def explore(state: SupervisorState) -> dict[str, Any]:
        explorer = components["explorer"]
        set_spec = getattr(explorer, "set_spec", None)
        if callable(set_spec) and state.get("spec"):
            set_spec(Spec.model_validate(state["spec"]))
        graph, elements = explorer.explore(state["target_url"])
        emit(state, "page_discovered", agent="explorer", payload={
            "url": state["target_url"], "page_count": len(graph.nodes), "element_count": len(elements),
        })
        explore_report = _state_coverage_report(
            app_graph=graph,
            discovered_elements=elements,
            spec=state.get("spec"),
            target_url=state["target_url"],
            description=state.get("spec_description") or "",
            explicit_journeys=bool(state.get("explicit_journeys")),
            events=_read_layout_events(layout),
            action_events=getattr(explorer, "action_events", ()),
        )
        emit(state, "coverage_update", agent="explorer", payload=explore_report.to_event_payload(phase="explore"))
        return {
            "app_graph": graph.model_dump(mode="json"),
            "discovered_elements": [item.model_dump(mode="json") for item in elements],
        }

    def generate(state: SupervisorState) -> dict[str, Any]:
        from oculus.config import settings

        spec = Spec.model_validate(state["spec"])
        generator = components["playbook"]
        set_elements = getattr(generator, "set_elements", None)
        if callable(set_elements):
            set_elements([ElementCatalogEntry.model_validate(item) for item in state["discovered_elements"]])
        set_app_graph = getattr(generator, "set_app_graph", None)
        if callable(set_app_graph):
            set_app_graph(AppGraph.model_validate(state.get("app_graph") or {}))
        candidate = state.get("reusable_test_plan") or {}
        plan_reuse = {"reused": False, "reason": "no_compatible_candidate"}
        if candidate and not state.get("explicit_journeys"):
            from oculus.incremental import (
                TEST_PLAN_SCHEMA_VERSION,
                fingerprint_surfaces,
                spec_fingerprint,
                surface_set_fingerprint,
            )

            graph = AppGraph.model_validate(state.get("app_graph") or {})
            surfaces, unknown = fingerprint_surfaces(graph.nodes)
            current_spec_fingerprint = spec_fingerprint(state["spec"])
            current_surface_fingerprint = surface_set_fingerprint(surfaces, unknown)
            candidate_cases = candidate.get("test_cases")
            provenance = candidate.get("dependency_provenance")
            case_ids = [str(case.get("id") or "") for case in candidate_cases or [] if isinstance(case, dict)]
            provenance_ids = [str(item.get("test_id") or "") for item in provenance or []
                              if isinstance(item, dict)]
            valid_plan = (
                candidate.get("application_id") == state.get("application_id")
                and candidate.get("application_revision") == state.get("application_revision")
                and candidate.get("deployment_id") == state.get("deployment_id")
                and candidate.get("spec_fingerprint") == current_spec_fingerprint
                and candidate.get("surface_fingerprint") == current_surface_fingerprint
                and candidate.get("surface_complete") is True
                and candidate.get("dependencies_complete") is True
                and candidate.get("plan_schema_version") == TEST_PLAN_SCHEMA_VERSION
                and not unknown and bool(candidate_cases)
                and len(case_ids) == len(candidate_cases)
                and len(set(case_ids)) == len(case_ids)
                and len(set(provenance_ids)) == len(provenance_ids)
                and set(case_ids) == set(provenance_ids)
            )
            if valid_plan:
                cases = [TestCase.model_validate(item) for item in candidate_cases]
                valid_plan = all(case.dependencies_complete and case.dependency_surfaces for case in cases)
                valid_plan = valid_plan and all(
                    bool(item.get("complete")) and bool(item.get("surfaces"))
                    for item in provenance
                )
            if valid_plan:
                accessibility_cases = getattr(generator, "accessibility_cases", None)
                if callable(accessibility_cases):
                    audits = accessibility_cases(remaining_case_budget=settings.playbook_max_cases)
                    if audits:
                        cases = cases[:max(0, settings.playbook_max_cases - len(audits))] + audits
                plan_reuse = {
                    "reused": True,
                    "reason": "compatible_cached_plan",
                    "source_run_id": candidate.get("run_id"),
                    "candidate_source": candidate.get("candidate_source", "postgres"),
                }
                emit(state, "action", agent="supervisor", payload={
                    "kind": "test_plan_reused", "source_run_id": candidate.get("run_id"),
                    "case_count": len(cases), "candidate_source": plan_reuse["candidate_source"],
                })
                return {
                    "generated_test_cases": [item.model_dump(mode="json") for item in cases],
                    "plan_reuse": plan_reuse,
                }
            plan_reuse["reason"] = "candidate_incompatible"
            cache_key = state.get("reusable_test_plan_cache_key")
            if cache_key:
                from oculus.cache import cache

                cache.delete_key(cache_key)

        journeys = list(spec.journeys)
        if not state.get("explicit_journeys"):
            # Journeys the user wrote are kept as-is; model-planned ones must match the app.
            journeys, dropped = split_grounded(journeys, state.get("app_graph") or {},
                                               str(state["target_url"]), state.get("spec_description") or "")
            for case, reason in dropped:
                emit(state, "action", agent="supervisor",
                     payload={"kind": "journey_skipped", "test_id": case.id, "journey": case.journey, "reason": reason})
        playbook_cases = list(generator.generate(spec))
        cases = journeys + playbook_cases
        accessibility_cases = getattr(generator, "accessibility_cases", None)
        if callable(accessibility_cases):
            audits = accessibility_cases(
                remaining_case_budget=max(0, settings.playbook_max_cases - len(journeys))
            )
            if audits:
                playbook_budget = max(0, settings.playbook_max_cases - len(journeys) - len(audits))
                cases = journeys + playbook_cases[:playbook_budget] + audits
        return {"generated_test_cases": [item.model_dump(mode="json") for item in cases],
                "plan_reuse": plan_reuse}

    def bind(state: SupervisorState) -> dict[str, Any]:
        cases = [TestCase.model_validate(item) for item in state["generated_test_cases"]]
        elements = [ElementCatalogEntry.model_validate(item) for item in state["discovered_elements"]]
        bound = components["binder"].bind(cases, elements)
        # Open the dialog or menu a control lives in before the step that uses it.
        from oculus.agents.reveal import add_reveal_steps

        bound = add_reveal_steps(bound, elements, str(state.get("target_url") or "") or None)
        profiles = state.get("run_profiles") or []
        raw_bindings = getattr(components["binder"], "last_results", None)
        if profiles:
            bound, raw_bindings = expand_profile_cases(bound, raw_bindings, profiles)
        app_graph = AppGraph.model_validate(state.get("app_graph") or {})
        bound, raw_bindings = expand_auth_role_cases(bound, raw_bindings, app_graph.auth_role_status)
        updates = {"test_cases": [item.model_dump(mode="json") for item in bound]}
        binding_results = raw_bindings
        if binding_results is not None:
            updates["binding_results"] = [
                item if isinstance(item, dict) else item.model_dump(mode="json") for item in binding_results
            ]
        return updates

    def select(state: SupervisorState) -> dict[str, Any]:
        from oculus.incremental import (
            compare_surfaces,
            fingerprint_surfaces,
            select_cases,
        )

        app_graph = AppGraph.model_validate(state.get("app_graph") or {})
        current, uncaptured = fingerprint_surfaces(app_graph.nodes)
        previous = state.get("previous_surface_fingerprints") or {}
        changes = compare_surfaces(previous, current, uncaptured)
        fallback_reasons: list[str] = []
        if state.get("scan_mode", "full") == "incremental":
            if not previous:
                fallback_reasons.append("no_complete_baseline")
            if changes["unknown"] or uncaptured:
                fallback_reasons.append("surface_capture_incomplete")
            if not state.get("deployment_id") or not state.get("previous_deployment_id"):
                fallback_reasons.append("deployment_identity_unknown")
            elif state.get("deployment_id") != state.get("previous_deployment_id"):
                fallback_reasons.append("deployment_changed")
        else:
            fallback_reasons.append("full_scan_requested")
        spec = Spec.model_validate(state["spec"]) if state.get("spec") else Spec(
            description=state.get("spec_description") or "Application test",
        )
        cases = [TestCase.model_validate(item) for item in state.get("test_cases", [])]
        decisions = select_cases(
            cases, spec, changed_surfaces=changes["new"] + changes["changed"],
            full_fallback_reasons=fallback_reasons,
            baseline_trusted=(
                bool(previous)
                and bool(state.get("deployment_id"))
                and state.get("deployment_id") == state.get("previous_deployment_id")
                and not changes["unknown"]
                and not uncaptured
            ),
        )
        skipped_count = sum(1 for item in decisions if not item["selected"])
        analysis = {
            "requested_mode": state.get("scan_mode", "full"),
            "execution_mode": "incremental" if skipped_count else "full",
            "fallback_reasons": fallback_reasons,
            "surface_fingerprint_version": 1,
            "surface_changes": changes,
            "uncaptured_surfaces": uncaptured,
            "test_selection": decisions,
            "selected_count": sum(1 for item in decisions if item["selected"]),
            "skipped_count": skipped_count,
        }
        emit(state, "selection_update", agent="selector", payload=analysis)
        return {
            "surface_fingerprints": current,
            "surface_changes": changes,
            "test_selection": decisions,
            "incremental_analysis": analysis,
        }

    def dispatch_tests(state: SupervisorState):  # -> list[Send]; LangGraph resolves hints at module scope
        """Fan the bound cases out to parallel workers, one Send per shard."""
        shared = {key: state[key] for key in ("run_id", "target_url") if key in state}
        shared["binding_results"] = state.get("binding_results", [])
        selected_ids = {item["test_id"] for item in state.get("test_selection", []) if item.get("selected")}
        cases = [case for case in state.get("test_cases", []) if case.get("id") in selected_ids]
        shards = plan_shards(cases, test_workers)
        return [Send("test", {**shared, "worker_id": index, "worker_count": len(shards), "shard": shard})
                for index, shard in enumerate(shards)]

    def dispatch_adaptive(state: SupervisorState):
        completed_ids = {item.get("test_id") for item in state.get("test_results", [])}
        cases = [case for case in state.get("adaptive_cases", []) if case.get("id") not in completed_ids]
        if not cases:
            return "oracles"
        shards = plan_shards(cases, test_workers)
        start_worker = max((int(item.get("worker_id", -1)) for item in state.get("test_worker_timings", [])),
                           default=-1) + 1
        shared = {key: state[key] for key in ("run_id", "target_url") if key in state}
        shared["binding_results"] = state.get("binding_results", [])
        return [Send("test", {**shared, "worker_id": start_worker + index,
                               "worker_count": len(shards), "shard": shard})
                for index, shard in enumerate(shards)]

    def test(state: SupervisorState) -> dict[str, Any]:
        """One parallel worker: run its shard of cases and append the results."""
        cases = [TestCase.model_validate(item) for item in state.get("shard", [])]
        tester = components["tester"]
        set_binding_results = getattr(tester, "set_binding_results", None)
        if callable(set_binding_results):
            set_binding_results(state.get("binding_results", []))
        started = time.time()
        run_shard = getattr(tester, "run_shard", None)
        if callable(run_shard):
            results = run_shard(cases, state["target_url"], worker_id=state.get("worker_id", 0))
        else:
            results = tester.run(cases, state["target_url"])
        return {
            "test_results": [item.model_dump(mode="json") for item in results],
            "test_worker_timings": [{
                "worker_id": state.get("worker_id", 0), "cases": len(cases),
                "started": started, "finished": time.time(),
            }],
        }

    def adaptive(state: SupervisorState) -> dict[str, Any]:
        """After the standard pass, run one bounded adaptive planning round."""
        from oculus import config
        from oculus.cancellation import RunCancelled
        from oculus.models import BudgetExceeded

        if state.get("adaptive_round", 0) >= 1:
            return {
                "adaptive_round": 1,
                "adaptive_cases": state.get("adaptive_cases", []),
                "adaptive_summary": state.get("adaptive_summary", {"added": 0, "round": 1}),
            }
        if not getattr(config.settings, "adaptive_cases_enabled", False):
            return {"adaptive_round": 1, "adaptive_cases": [], "adaptive_summary": {"added": 0}}
        planner = getattr(components["playbook"], "adapt", None)
        if not callable(planner):
            return {"adaptive_round": 1, "adaptive_cases": [], "adaptive_summary": {"added": 0}}
        try:
            candidates = planner(
                run_id=state["run_id"], target_url=str(state.get("target_url") or ""),
                graph=AppGraph.model_validate(state.get("app_graph") or {}),
                cases=[TestCase.model_validate(item) for item in state.get("test_cases", [])],
                results=[TestResult.model_validate(item) for item in state.get("test_results", [])],
                max_cases=getattr(config.settings, "adaptive_max_cases", 3),
            )
        except (BudgetExceeded, RunCancelled):
            raise
        except Exception as exc:  # noqa: BLE001 - optional planner failure preserves the standard pass
            logging.getLogger(__name__).warning("Adaptive test planning skipped (%s)", type(exc).__name__)
            candidates = []
        profiled, _ = expand_profile_cases(candidates, None, state.get("run_profiles") or [])
        truncated = len(profiled) > getattr(config.settings, "adaptive_max_cases", 3)
        profiled = profiled[:getattr(config.settings, "adaptive_max_cases", 3)]
        summary = {"added": len(profiled), "round": 1}
        if truncated:
            summary["truncated_by_run_cap"] = True
        if profiled:
            emit(state, "action", agent="playbook", payload={"kind": "adaptive_cases_added", **summary})
        return {
            "adaptive_round": 1,
            "adaptive_cases": [item.model_dump(mode="json") for item in profiled],
            "adaptive_summary": summary,
        }

    def oracles(state: SupervisorState) -> dict[str, Any]:
        cases_in_order = [TestCase.model_validate(row) for row in (
            [*state.get("test_cases", []), *state.get("adaptive_cases", [])]
        )]
        by_case = {item.id: item for item in cases_in_order}
        # Workers finish in any order; evaluate (and emit) in plan order so parallel and
        # sequential runs produce the same sequence of findings.
        position = {case.id: index for index, case in enumerate(cases_in_order)}
        results = sorted((TestResult.model_validate(item) for item in state.get("test_results", [])),
                         key=lambda item: position.get(item.test_id, len(position)))
        coverage_report = _state_coverage_report(
            app_graph=state.get("app_graph"),
            discovered_elements=state.get("discovered_elements", ()),
            spec=state.get("spec"),
            test_cases=cases_in_order,
            test_results=results,
            target_url=state["target_url"],
            description=state.get("spec_description") or "",
            explicit_journeys=bool(state.get("explicit_journeys")),
            events=_read_layout_events(layout),
        )
        emit(state, "coverage_update", agent="tester", payload=coverage_report.to_event_payload(
            phase="test",
            extra={"executed": len(results), "planned": len(cases_in_order)},
        ))
        set_context = getattr(components["oracle"], "set_context", None)
        if callable(set_context):
            set_context(list(by_case.values()))
        findings: list[Finding] = []
        evidence: dict[str, Evidence] = {}
        # The live tester streams findings as cases finish; don't announce them twice.
        already_emitted = set(getattr(components["tester"], "emitted_finding_ids", ()))
        for result in results:
            for finding in components["oracle"].evaluate(result):
                case = by_case.get(result.test_id)
                if case is not None:
                    finding = finding.model_copy(update={"steps": case.steps})
                findings.append(finding)
                evidence[finding.id] = result.evidence.model_copy(update={"finding_id": finding.id})
                if finding.id not in already_emitted:
                    emit(state, "finding_created", agent="oracle", payload=finding.model_dump(mode="json"))
        return {
            "findings": [item.model_dump(mode="json") for item in findings],
            "evidence_by_finding": {key: value.model_dump(mode="json") for key, value in evidence.items()},
        }

    def gate(state: SupervisorState) -> dict[str, Any]:
        findings = [Finding.model_validate(item) for item in state["findings"]]
        evidence = {key: Evidence.model_validate(item) for key, item in state["evidence_by_finding"].items()}
        evaluate_many = getattr(components["gate"], "evaluate_many", None)
        if callable(evaluate_many):
            results = evaluate_many(findings)
        else:
            results = [components["gate"].evaluate(item, evidence[item.id]) for item in findings]
        reproductions = getattr(components["gate"], "reproduction", {})
        for finding_id, reproduction in reproductions.items():
            if finding_id in evidence:
                evidence[finding_id] = evidence[finding_id].model_copy(update={"reproduction": reproduction})
        if not getattr(components["gate"], "published_live", False):
            for result in results:
                emit(state, "gate_result", agent="gate", payload=result.model_dump(mode="json"))
        return {
            "gates": [item.model_dump(mode="json") for item in results],
            "gated_evidence_by_finding": {key: value.model_dump(mode="json") for key, value in evidence.items()},
            "accepted_finding_ids": [item.finding_id for item in results if item.verdict == "ACCEPTED"],
            "rejected_finding_ids": [item.finding_id for item in results if item.verdict != "ACCEPTED"],
        }

    def red_team(state: SupervisorState) -> dict[str, Any]:
        spec = Spec.model_validate(state["spec"])
        findings = [Finding.model_validate(item) for item in state["findings"]]
        evidence = {key: Evidence.model_validate(item) for key, item in state["gated_evidence_by_finding"].items()}
        # Each finding's review (one model call plus browser replays) is independent, so
        # they run in parallel; the shared rate limiter and run budget are thread-safe.
        # Verdicts are emitted as each one lands, so the dashboard shows progress.
        verify_many = getattr(components["red_team"], "verify_many", None)
        if callable(verify_many):
            # Batched model review (no browser): one pass, verdicts emitted together.
            results = verify_many(findings, spec, evidence)
            for result in results:
                emit(state, "verification_result", agent="red_team", payload=result.model_dump(mode="json"))
            return {
                "verifications": [item.model_dump(mode="json") for item in results],
                "verified_finding_ids": [item.finding_id for item in results if item.verdict == "CONFIRMED"],
            }
        from oculus.config import settings

        workers = max(1, min(settings.test_concurrency, len(findings)))
        by_id: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="red-team") as pool:
            futures = {pool.submit(components["red_team"].verify, item, spec, evidence[item.id]): item
                       for item in findings}
            for future in as_completed(futures):
                result = future.result()
                by_id[futures[future].id] = result
                emit(state, "verification_result", agent="red_team", payload=result.model_dump(mode="json"))
        results = [by_id[item.id] for item in findings]
        return {
            "verifications": [item.model_dump(mode="json") for item in results],
            "verified_finding_ids": [item.finding_id for item in results if item.verdict == "CONFIRMED"],
        }

    def dedupe(state: SupervisorState) -> dict[str, Any]:
        from oculus.reporter.deduplicator import deduplicate_findings

        findings = [Finding.model_validate(item) for item in state["findings"]]
        accepted = set(state.get("accepted_finding_ids", []))
        # Represent each group with a gate-accepted member when one exists, so the
        # reporter does not silently drop a real bug because group[0] was flaky.
        evidence = {key: Evidence.model_validate(item)
                    for key, item in state.get("gated_evidence_by_finding", {}).items()}
        unique = [next((item for item in group if item.id in accepted), group[0])
                  for group in deduplicate_findings(findings, evidence)]
        return {"deduplicated_findings": [item.model_dump(mode="json") for item in unique]}

    def report(state: SupervisorState) -> dict[str, Any]:
        findings = [Finding.model_validate(item) for item in state["deduplicated_findings"]]
        gates = [GateResult.model_validate(item) for item in state["gates"]]
        verifications = [VerificationResult.model_validate(item) for item in state["verifications"]]
        evidence = {key: Evidence.model_validate(item) for key, item in state["gated_evidence_by_finding"].items()}
        reports = components["reporter"].build(findings, gates, verifications, evidence)
        reports = _attach_other_screencasts(
            reports, [Finding.model_validate(item) for item in state.get("findings", [])], evidence)
        for item in reports:
            emit(state, "bug_reported", agent="reporter", payload=item.model_dump(mode="json"))
        return {"bugs_found": [item.model_dump(mode="json") for item in reports]}

    def export(state: SupervisorState) -> dict[str, Any]:
        passed = {item["test_id"] for item in state.get("test_results", []) if item.get("verdict") == "PASS"}
        all_cases = [TestCase.model_validate(item) for item in (
            [*state.get("test_cases", []), *state.get("adaptive_cases", [])]
        )]
        cases = [case for case in all_cases if case.id in passed] if state.get("test_results") else all_cases
        set_context = getattr(components["exporter"], "set_context", None)
        if callable(set_context):
            set_context(
                spec=Spec.model_validate(state["spec"]) if state.get("spec") else None,
                bugs=[BugReport.model_validate(item) for item in state.get("bugs_found", [])],
                findings=[Finding.model_validate(item) for item in state.get("findings", [])],
                test_cases=all_cases,
            )
        paths = components["exporter"].export(cases, layout.tests_dir)
        return {"exports": [str(path) for path in paths]}

    operations = {
        "parse_spec": parse,
        "explore": explore,
        "generate_tests": generate,
        "bind": bind,
        "select": select,
        "test": test,
        "adaptive": adaptive,
        "oracles": oracles,
        "gate": gate,
        "red_team": red_team,
        "dedupe": dedupe,
        "report": report,
        "export": export,
    }
    builder = StateGraph(SupervisorState)
    for phase, role in PHASES:
        builder.add_node(phase, phase_node(phase, role, operations[phase]))
    builder.add_edge(START, PHASES[0][0])
    for (phase, _), (next_phase, _) in pairwise(PHASES):
        if next_phase == "test":
            builder.add_conditional_edges(phase, dispatch_tests, ["test"])
        elif phase == "adaptive":
            builder.add_conditional_edges(phase, dispatch_adaptive, ["test", "oracles"])
        else:
            builder.add_edge(phase, next_phase)
    builder.add_edge(PHASES[-1][0], END)
    return builder.compile(checkpointer=checkpointer)


def _in_plan_order(result: dict[str, Any]) -> list[TestResult]:
    """Test results in the order cases were planned, however the parallel workers finished."""
    cases = [*result.get("test_cases", []), *result.get("adaptive_cases", [])]
    position = {item["id"]: index for index, item in enumerate(cases)}
    return sorted((TestResult.model_validate(item) for item in result.get("test_results", [])),
                  key=lambda item: position.get(item.test_id, len(position)))


def _read_layout_events(layout: RunArtifactLayout) -> list[RunEvent]:
    if not layout.events_path.is_file():
        return []
    events: list[RunEvent] = []
    for line in layout.events_path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if raw:
            events.append(RunEvent.model_validate_json(raw))
    return events


def _grounded_spec(spec: Any, app_graph: Any, target_url: str | None, description: str,
                   explicit_journeys: bool) -> Any:
    """The spec with only journeys that exist in the explored app, for coverage.

    A vague description ("test the site") can lead the parser to plan journeys for pages
    the app does not have; they are never tested, so they must not count against coverage."""
    if spec is None or explicit_journeys or not target_url:
        return spec
    parsed = spec if isinstance(spec, Spec) else Spec.model_validate(spec)
    graph = app_graph.model_dump(mode="json") if isinstance(app_graph, AppGraph) else (app_graph or {})
    kept, dropped = split_grounded(list(parsed.journeys), graph, target_url, description)
    if not dropped:
        return parsed
    kept_ids = {journey.id for journey in kept}
    return parsed.model_copy(update={
        "journeys": kept,
        "claims": [claim for claim in parsed.claims
                   if not claim.journey_ids or set(claim.journey_ids) & kept_ids],
    })


def _salvage_reports(result: Mapping[str, Any], components: Mapping[str, Any]) -> list[BugReport]:
    """Reports for gate-accepted findings when the budget stopped the run before the report phase.

    The gate has already replayed these findings, and building a report needs no model
    call, so stopping the run must not throw them away. Findings the Red Team never
    reviewed are marked SKIPPED (the reporter then labels them "verified_by: none");
    findings that require Red Team confirmation are still withheld by the reporter.
    """
    gates = [GateResult.model_validate(item) for item in result.get("gates", [])]
    accepted = set(result.get("accepted_finding_ids", []))
    if not gates or not accepted:
        return []
    try:
        from oculus.reporter.deduplicator import deduplicate_findings

        evidence = {key: Evidence.model_validate(item)
                    for key, item in result.get("gated_evidence_by_finding", {}).items()}
        findings = [Finding.model_validate(item) for item in result.get("findings", [])
                    if item.get("id") in accepted]
        unique = [group[0] for group in deduplicate_findings(findings, evidence)]
        reviewed = {item["finding_id"]: VerificationResult.model_validate(item)
                    for item in result.get("verifications", [])}
        verifications = [reviewed.get(item.id) or VerificationResult(
            finding_id=item.id, verdict="SKIPPED",
            reason="The run stopped at its budget before the Red Team review; reported on the gate's replays.",
        ) for item in unique]
        reports = components["reporter"].build(unique, gates, verifications, evidence)
        return _attach_other_screencasts(list(reports), findings, evidence)
    except Exception:
        logging.getLogger(__name__).exception("Could not build reports after the budget stopped the run")
        return []


def _state_coverage_report(
    *,
    app_graph: Any = None,
    discovered_elements: Sequence[Any] = (),
    spec: Any = None,
    test_cases: Sequence[Any] = (),
    test_results: Sequence[Any] = (),
    target_url: str | None = None,
    events: Sequence[RunEvent] = (),
    action_events: Sequence[Mapping[str, Any]] = (),
    description: str = "",
    explicit_journeys: bool = False,
):
    from oculus.coverage import compute_coverage

    spec = _grounded_spec(spec, app_graph, target_url, description, explicit_journeys)

    return compute_coverage(
        app_graph=app_graph,
        discovered_elements=discovered_elements,
        spec=spec,
        test_cases=test_cases,
        test_results=test_results,
        events=events,
        action_events=action_events,
        target_url=target_url,
    )


def _default_test_workers() -> int:
    from oculus.config import settings

    return settings.test_concurrency


def _test_phase_metrics(timings: list[dict[str, Any]]) -> dict[str, Any]:
    """Wall-clock time of the test phase: first worker start to last worker finish."""
    if not timings:
        return {}
    started = min(item["started"] for item in timings)
    finished = max(item["finished"] for item in timings)
    return {
        "test_workers": len(timings),
        "test_phase_seconds": round(finished - started, 3),
        "test_worker_seconds": {str(item["worker_id"]): round(item["finished"] - item["started"], 3)
                                for item in sorted(timings, key=lambda item: item["worker_id"])},
    }


def run_supervisor(
    components: Mapping[str, Any],
    *,
    target_url: str,
    spec_description: str,
    output_dir: str | Path,
    run_id: str,
    scan_mode: str = "full",
    profiles: list[dict[str, Any]] | None = None,
    fault_profiles: list[str] | None = None,
    fault_disposable_state: bool = False,
    previous_surface_fingerprints: dict[str, str] | None = None,
    deployment_id: str | None = None,
    previous_deployment_id: str | None = None,
    application_id: str | None = None,
    application_revision: int = 1,
    reusable_test_plan: dict[str, Any] | None = None,
    reusable_test_plan_cache_key: str = "",
    resume: bool = False,
    journeys: list[TestCase] | None = None,
    test_workers: int | None = None,
) -> dict[str, Any]:
    """Invoke or resume one graph run using its per-run SQLite checkpoint DB.

    ``test_workers`` sets how many parallel workers run the test phase (default
    ``OCULUS_TEST_CONCURRENCY``). With LangSmith tracing enabled (``LANGSMITH_TRACING=true``
    and an API key), each run is traced with its run id and worker count as metadata.
    """
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langsmith import tracing_context

    from oculus.models import BudgetExceeded
    from oculus.recorded.tape import get_run_tape
    from oculus.safety.budget import (
        BudgetKillSwitch,
        BudgetManager,
        BudgetPolicy,
        CredentialStore,
        configured_model_specs,
        get_run_budget,
        get_run_credentials,
        register_run_budget,
        register_run_credentials,
        release_run_budget,
        release_run_credentials,
    )

    root = Path(output_dir)
    from oculus_contracts.models import RunProfile

    profile_models = [RunProfile.model_validate(item) for item in (profiles or [])]
    if profile_models and scan_mode == "incremental":
        raise ValueError("Browser profile matrices require a full scan")
    profile_ids = [profile.id for profile in profile_models]
    if len(profile_ids) != len(set(profile_ids)):
        raise ValueError("Run profile IDs must be unique")
    profile_values = [profile.model_dump(mode="json") for profile in profile_models]
    fault_profile_values = list(dict.fromkeys(fault_profiles or []))
    if not set(fault_profile_values) <= {"offline", "3g", "race"}:
        raise ValueError("Unsupported fault profile")
    if len(fault_profile_values) != len(fault_profiles or []):
        raise ValueError("Fault profile IDs must be unique")
    from oculus.safety.guard import get_run_guard

    if "race" in fault_profile_values and not fault_disposable_state:
        raise ValueError("Race campaigns require explicit confirmation of disposable test state")
    get_run_guard(
        run_id, target_url, fault_profiles=fault_profile_values,
        fault_disposable_state=fault_disposable_state,
    )
    layout = RunArtifactLayout(root / "runs", run_id).initialize()
    metadata_path = layout.run_dir / "run.json"
    # Wall-clock run time for the dashboard (a resumed run counts from the resume).
    run_started_at = time.monotonic()

    tape = get_run_tape(run_id)
    recorded_models = tape.model_settings() if tape is not None and tape.playing else None
    owns_budget = get_run_budget(run_id) is None
    budget_manager = get_run_budget(run_id) or register_run_budget(
        run_id,
        BudgetManager(
            run_id=run_id,
            policy=tape.budget_policy() if recorded_models is not None else BudgetPolicy.from_env(),
            event_bus=components["event_bus"],
            layout=layout,
        ),
    )
    if recorded_models is None:
        budget_manager.seed_models()
    owns_credentials = get_run_credentials(run_id) is None
    if owns_credentials:
        register_run_credentials(run_id, CredentialStore.from_env())

    if resume:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata.get("profiles", []) != profile_values:
            raise ValueError("Cannot resume a run with a different browser profile matrix")
        if metadata.get("fault_profiles", []) != fault_profile_values:
            raise ValueError("Cannot resume a run with different fault profile authorization")
        if metadata.get("fault_disposable_state", False) != fault_disposable_state:
            raise ValueError("Cannot resume a run with different disposable-state confirmation")
        target_url = metadata["target_url"]
        spec_description = metadata["spec_description"]
        if layout.state_path.is_file():
            saved_state = json.loads(layout.state_path.read_text(encoding="utf-8"))
            if saved_state.get("complete") is True:
                raise ValueError(f"Run {run_id} is already complete")
        _repair_event_tail(layout.events_path)
        initial_state = None
    else:
        if layout.events_path.exists():
            raise FileExistsError(f"Run already exists: {run_id}; use resume=True to continue it")
        metadata_path.write_text(json.dumps({
            "run_id": run_id,
            "target_url": target_url,
            "spec_description": spec_description,
            "scan_mode": scan_mode,
            "profiles": profile_values,
            "fault_profiles": fault_profile_values,
            "fault_disposable_state": fault_disposable_state,
        }, indent=2) + "\n", encoding="utf-8")
        initial_state = {
            "run_id": run_id,
            "target_url": target_url,
            "spec_description": spec_description,
            "output_dir": str(root),
            "scan_mode": scan_mode,
            "run_profiles": profile_values,
            "adaptive_round": 0,
            "previous_surface_fingerprints": previous_surface_fingerprints or {},
            "deployment_id": deployment_id,
            "previous_deployment_id": previous_deployment_id,
            "application_id": application_id,
            "application_revision": application_revision,
            "reusable_test_plan": reusable_test_plan or {},
            "reusable_test_plan_cache_key": reusable_test_plan_cache_key,
            "explicit_journeys": [case.model_dump(mode="json") for case in (journeys or [])],
        }
        initial_models = configured_model_specs(recorded_models)
        components["event_bus"].emit(RunEvent(
            id=uuid4().hex, run_id=run_id, agent="supervisor", correlation_id=run_id,
            type="run_started", payload={
                "target_url": target_url,
                "spec": spec_description,
                "models": initial_models,
                "profiles": profile_values,
                "fault_profiles": fault_profile_values,
                "fault_disposable_state": fault_disposable_state,
            },
        ))
        budget_manager.emit_update(phase="initialized")

    checkpointer_path = layout.run_dir / "checkpoints.sqlite3"
    budget_hit: BudgetKillSwitch | None = None
    try:
        with SqliteSaver.from_conn_string(str(checkpointer_path)) as checkpointer:
            graph = build_supervisor_graph(components, layout, checkpointer=checkpointer, test_workers=test_workers)
            workers = test_workers if test_workers is not None else _default_test_workers()
            config = {
                "configurable": {"thread_id": run_id},
                "run_name": f"oculus-run-{run_id}",
                "tags": ["oculus", f"workers:{workers}"],
                "metadata": {"oculus_run_id": run_id, "target_url": target_url, "test_workers": workers},
            }
            try:
                # Playing a recording sends nothing out, so it is not traced either.
                with tracing_context(enabled=False) if recorded_models is not None else nullcontext():
                    result = graph.invoke(initial_state, config)
            except (BudgetKillSwitch, BudgetExceeded) as exc:
                snapshot = graph.get_state(config)
                result = dict(snapshot.values) if snapshot and snapshot.values else dict(initial_state or {})
                budget_hit = (
                    exc
                    if isinstance(exc, BudgetKillSwitch)
                    else BudgetKillSwitch(limit="calls", reason=str(exc), snapshot=budget_manager.snapshot())
                )
            except Exception as exc:
                components["event_bus"].emit(RunEvent(
                    id=uuid4().hex, run_id=run_id, agent="supervisor", correlation_id=run_id,
                    type="error", payload={"message": f"{type(exc).__name__}: {exc}"},
                ))
                raise

        salvaged = 0
        if budget_hit is not None and not result.get("bugs_found"):
            reports = _salvage_reports(result, components)
            salvaged = len(reports)
            result["bugs_found"] = [item.model_dump(mode="json") for item in reports]
            for item in reports:
                components["event_bus"].emit(RunEvent(
                    id=uuid4().hex, run_id=run_id, agent="reporter", correlation_id=item.id,
                    type="bug_reported", payload=item.model_dump(mode="json"),
                ))

        budget_snap = budget_manager.snapshot(phase="summary")
        parsed_spec = Spec.model_validate(result["spec"]) if result.get("spec") else Spec(description=spec_description)
        findings = [Finding.model_validate(item) for item in result.get("findings", [])]
        accepted_ids = set(result.get("accepted_finding_ids", []))
        rejected_ids = set(result.get("rejected_finding_ids", []))
        verified_ids = set(result.get("verified_finding_ids", []))
        ordered_results = _in_plan_order(result)
        discovered_elements = [ElementCatalogEntry.model_validate(item) for item in result.get("discovered_elements", [])]
        planned_cases = [TestCase.model_validate(item) for item in (
            [*result.get("test_cases", []), *result.get("adaptive_cases", [])]
        )]
        parsed_app_graph = AppGraph.model_validate(result.get("app_graph", {}))
        final_coverage = _state_coverage_report(
            app_graph=parsed_app_graph,
            discovered_elements=discovered_elements,
            spec=parsed_spec,
            test_cases=planned_cases,
            test_results=ordered_results,
            target_url=target_url,
            events=_read_layout_events(layout),
            description=str(result.get("spec_description") or ""),
            explicit_journeys=bool(result.get("explicit_journeys")),
        )
        from oculus.reporter.outcome import explained

        verdicts = [item.verdict for item in explained(ordered_results, planned_cases, target_url)]
        run_metrics: dict[str, Any] = {
            "journeys": len(result.get("test_results", [])),
            "adaptive_cases": len(result.get("adaptive_cases", [])),
            "passed": verdicts.count("PASS"),
            "failed": verdicts.count("FAIL"),
            "raw_findings": len(findings),
            **_test_phase_metrics(result.get("test_worker_timings", [])),
            "run_seconds": round(time.monotonic() - run_started_at, 1),
            "exported_tests": len(result.get("exports", [])),
            "tokens_used": budget_snap["tokens_used"],
            "llm_calls": budget_snap["calls_used"],
            "steps_used": budget_snap["steps_used"],
            "estimated_cost_usd": budget_snap["estimated_cost_usd"],
            "test_plan_reused": bool(result.get("plan_reuse", {}).get("reused")),
            "test_plan_source_run_id": result.get("plan_reuse", {}).get("source_run_id"),
            "test_plan_candidate_source": result.get("plan_reuse", {}).get("candidate_source"),
        }
        if budget_hit is not None:
            run_metrics["salvaged_reports"] = salvaged
            run_metrics["budget_exceeded"] = True
            run_metrics["budget_limit"] = budget_hit.limit
            run_metrics["budget_reason"] = budget_hit.reason

        state = QAState(
            target_url=target_url,
            spec=parsed_spec,
            app_graph=parsed_app_graph,
            discovered_elements=discovered_elements,
            test_cases=planned_cases,
            test_results=ordered_results,
            findings=findings,
            accepted_findings=[item for item in findings if item.id in accepted_ids],
            verified_findings=[item for item in findings if item.id in verified_ids],
            rejected_findings=[item for item in findings if item.id in rejected_ids],
            bugs_found=[BugReport.model_validate(item) for item in result.get("bugs_found", [])],
            coverage=final_coverage.as_state_dict(),
            metrics=run_metrics,
            incremental_analysis=result.get("incremental_analysis", {}),
            iteration=1,
            complete=budget_hit is None,
        )
        layout.write_state(state.model_dump(mode="json"))
        (layout.run_dir / "generated_test_cases.json").write_text(json.dumps(
            result.get("generated_test_cases", []), ensure_ascii=False, indent=2,
        ) + "\n", encoding="utf-8")
        (layout.run_dir / "adaptive_test_cases.json").write_text(json.dumps(
            result.get("adaptive_cases", []), ensure_ascii=False, indent=2,
        ) + "\n", encoding="utf-8")
        # The dashboard's report cards show each bug's gate and Red Team outcome next to it.
        for name, key in (("gate_results.json", "gates"), ("verification_results.json", "verifications")):
            (layout.reports_dir / name).write_text(
                json.dumps(result.get(key, []), indent=2) + "\n", encoding="utf-8")
        from oculus.reporter.exporters import write_exports

        written = write_exports(
            list(state.bugs_found), layout.reports_dir, target_url=target_url, run_id=run_id,
            results=[TestResult.model_validate(row) for row in result.get("test_results", [])],
            cases=planned_cases)
        try:
            from oculus.reporter.document import render_pdf_file

            render_pdf_file(written["html"], layout.reports_dir / "bug_report.pdf")
        except Exception:
            logging.getLogger(__name__).exception("Could not render the bug report PDF")
        components["event_bus"].emit(RunEvent(
            id=uuid4().hex, run_id=run_id, agent="supervisor", correlation_id=run_id,
            type="run_completed", payload={
                "status": "budget_exceeded" if budget_hit is not None else "completed",
                "budget_exceeded": budget_hit is not None,
                **({"limit_hit": budget_hit.limit, "salvaged_reports": salvaged} if budget_hit is not None else {}),
                "finding_count": len(findings),
                "adaptive_case_count": len(result.get("adaptive_cases", [])),
                "duration_seconds": round(time.monotonic() - run_started_at, 1),
            },
        ))
        return {
            "run_id": run_id,
            "artifact_dir": str(layout.run_dir),
            "state": state,
            "exports": result.get("exports", []),
            "reports": state.bugs_found,
            "budget_exceeded": budget_hit is not None,
            "incremental_analysis": result.get("incremental_analysis", {}),
            "adaptive_summary": result.get("adaptive_summary", {"added": 0}),
            **({"budget_limit": budget_hit.limit} if budget_hit is not None else {}),
        }
    finally:
        if owns_budget:
            release_run_budget(run_id)
        if owns_credentials:
            release_run_credentials(run_id)


def _repair_event_tail(events_path: Path) -> None:
    """Discard only an unterminated last record left by a hard process stop."""
    if not events_path.is_file():
        return
    content = events_path.read_bytes()
    if content and not content.endswith(b"\n"):
        last_record_end = content.rfind(b"\n") + 1
        events_path.write_bytes(content[:last_record_end])

