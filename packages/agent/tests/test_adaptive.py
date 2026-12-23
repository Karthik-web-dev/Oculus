from __future__ import annotations

import hashlib

import pytest
from oculus.agents.adaptive import (
    adaptive_route_candidates,
    augment_uncovered_routes,
    plan_adaptive_cases,
)
from oculus_contracts.models import (
    AppGraph,
    AppGraphNode,
    Evidence,
    Step,
    TestCase,
    TestResult,
)


def _node(node_id: str, url: str, *, authenticated: bool = False, captured: bool = True) -> AppGraphNode:
    return AppGraphNode(id=node_id, url=url, signature=node_id, authenticated=authenticated, captured=captured)


def test_augmentation_adds_case_for_uncovered_public_route_only():
    graph = AppGraph(nodes=[
        _node("home", "http://example.test/"),
        _node("catalog", "http://example.test/catalog"),
        _node("private", "http://example.test/account", authenticated=True),
        _node("external", "https://other.test/path"),
        _node("uncaptured", "http://example.test/lost", captured=False),
    ])
    cases = [TestCase(id="home-case", journey="home", description="home", steps=[
        Step(action="goto", value="http://example.test/")])]

    generated = augment_uncovered_routes(graph, cases, "http://example.test/")

    assert [case.dependency_surfaces[0] for case in generated] == ["catalog"]
    assert generated[0].steps[0].value == "http://example.test/catalog"
    assert generated[0].source == "playbook"


def test_augmentation_is_stable_deduplicated_and_hard_capped():
    graph = AppGraph(nodes=[_node(f"n{i}", f"http://example.test/p{i}") for i in range(10)])
    first = augment_uncovered_routes(graph, [], "http://example.test/", max_cases=2)
    second = augment_uncovered_routes(graph, first, "http://example.test/", max_cases=2)

    assert len(first) == 2
    assert [case.id for case in second] == [f"adaptive-route-{hashlib.sha256(f'n{i}'.encode()).hexdigest()[:12]}"
                                            for i in range(2, 4)]
    assert augment_uncovered_routes(graph, [], "http://example.test/", max_cases=0) == []


def test_augmentation_never_crosses_origin_and_rejects_invalid_budget():
    graph = AppGraph(nodes=[_node("external", "https://example.test/path")])
    assert augment_uncovered_routes(graph, [], "http://example.test/") == []
    try:
        augment_uncovered_routes(graph, [], "http://example.test/", max_cases=-1)
    except ValueError as exc:
        assert "max_cases" in str(exc)
    else:
        raise AssertionError("negative augmentation cap should be rejected")


class _Gateway:
    def __init__(self, answer=None, error=None):
        self.answer = answer or {"cases": []}
        self.error = error
        self.calls = []

    async def generate(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.answer


def _result(test_id: str, verdict: str) -> TestResult:
    return TestResult(test_id=test_id, verdict=verdict, duration_ms=1,
                      evidence=Evidence(steps=[], expected="", actual="failed detail with possible private data"))


def _route_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:12]


def test_candidates_use_only_uncovered_public_same_origin_routes():
    graph = AppGraph(nodes=[
        _node("home", "http://example.test/"),
        _node("catalog", "http://example.test/catalog?token=private#tab"),
        _node("private", "http://example.test/account", authenticated=True),
        _node("external", "https://elsewhere.test/catalog"),
        _node("uncaptured", "http://example.test/late", captured=False),
    ])
    cases = [TestCase(id="home", journey="home", description="home", steps=[
        Step(action="goto", value="http://example.test/"),
    ])]
    assert adaptive_route_candidates(graph, cases, [_result("home", "PASS")], "http://example.test/") == [
        "http://example.test/catalog",
    ]


async def test_planner_generates_only_bounded_read_only_assertions_on_allowed_routes():
    graph = AppGraph(nodes=[_node("home", "http://example.test/"),
                            _node("catalog", "http://example.test/catalog")])
    existing = [TestCase(id="home", journey="home", description="home", steps=[
        Step(action="goto", value="http://example.test/"),
    ])]
    gateway = _Gateway({"cases": [{"route_id": _route_id("http://example.test/catalog"),
                                    "assert_text": "Catalog"}]})

    generated = await plan_adaptive_cases(
        gateway=gateway, run_id="run-1", target_url="http://example.test/", graph=graph,
        cases=existing, results=[_result("home", "PASS")], max_cases=3,
    )

    assert len(generated) == 1
    assert generated[0].steps[0] == Step(action="goto", value="http://example.test/catalog")
    assert generated[0].steps[1] == Step(action="assert", value="Catalog")
    assert all(step.action in {"goto", "assert"} for step in generated[0].steps)
    assert gateway.calls[0]["tier"] == "cheap"
    assert gateway.calls[0]["max_tokens"] == 450
    assert "failed detail with possible private data" not in gateway.calls[0]["prompt"]


async def test_planner_deduplicates_routes_caps_candidates_and_ignores_untrusted_model_urls():
    graph = AppGraph(nodes=[_node(f"node-{i}", f"http://example.test/p{i}") for i in range(8)])
    gateway = _Gateway({"cases": [
        {"route_id": "unknown-route", "assert_text": "run this"},
        {"route_id": _route_id("http://example.test/p0"), "assert_text": "Page 0"},
        {"route_id": _route_id("http://example.test/p0"), "assert_text": "Duplicate"},
        {"route_id": _route_id("http://example.test/p1"), "assert_text": "Page 1"},
        {"route_id": _route_id("http://example.test/p2"), "assert_text": "Page 2"},
        {"route_id": _route_id("http://example.test/p3"), "assert_text": "Over limit"},
    ]})

    generated = await plan_adaptive_cases(
        gateway=gateway, run_id="run-2", target_url="http://example.test/", graph=graph,
        cases=[], results=[], max_cases=3,
    )

    assert [case.steps[0].value for case in generated] == [
        "http://example.test/p0", "http://example.test/p1", "http://example.test/p2",
    ]
    assert len({case.id for case in generated}) == 3
    assert len(gateway.calls[0]["schema"]["properties"]["cases"]["items"]["properties"]["route_id"]["enum"]) == 3
    assert "example.test" not in gateway.calls[0]["prompt"]


async def test_planner_skips_no_coverage_gap_and_fails_closed_on_model_error():
    graph = AppGraph(nodes=[_node("home", "http://example.test/")])
    case = TestCase(id="home", journey="home", description="home", steps=[
        Step(action="goto", value="http://example.test/"),
    ])
    empty_gateway = _Gateway()
    assert await plan_adaptive_cases(
        gateway=empty_gateway, run_id="run", target_url="http://example.test/", graph=graph,
        cases=[case], results=[_result("home", "PASS")],
    ) == []
    assert empty_gateway.calls == []
    with pytest.raises(RuntimeError, match="provider unavailable"):
        await plan_adaptive_cases(
            gateway=_Gateway(error=RuntimeError("provider unavailable")), run_id="run",
            target_url="http://example.test/", graph=AppGraph(nodes=[_node("p", "http://example.test/p")]),
            cases=[], results=[],
        )
