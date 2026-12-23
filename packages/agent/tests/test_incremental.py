from oculus.incremental import (
    compare_surfaces,
    fingerprint_surfaces,
    normalize_route,
    select_cases,
)
from oculus_contracts.models import AppGraphNode, Spec, SpecClaim, Step
from oculus_contracts.models import TestCase as CaseModel


def _case(case_id: str, path: str, *, category: str = "journey", claims: list[str] | None = None,
          dependencies: list[str] | None = None, complete: bool = False):
    return CaseModel(
        id=case_id,
        journey="journey",
        description="check behavior",
        steps=[Step(action="goto", value=f"https://app.test{path}")],
        category=category,
        claim_ids=claims or [],
        dependency_surfaces=dependencies or [],
        dependencies_complete=complete,
    )


def test_route_normalization_keeps_static_paths_and_unifies_ids():
    assert normalize_route("https://host.test/users/839/orders/7?tab=active") == "/users/{id}/orders/{id}"
    assert normalize_route("https://host.test/catalog") == "/catalog"


def test_surface_fingerprints_group_routes_and_separate_auth_contexts():
    nodes = [
        AppGraphNode(id="a", url="https://host.test/account/1", signature="one", authenticated=False),
        AppGraphNode(id="b", url="https://host.test/account/2", signature="two", authenticated=False),
        AppGraphNode(id="c", url="https://host.test/account/1", signature="one", authenticated=True),
        AppGraphNode(id="d", url="https://host.test/private", signature="partial", authenticated=True, captured=False),
    ]
    fingerprints, unknown = fingerprint_surfaces(nodes)
    assert set(fingerprints) == {"anonymous:/account/{id}", "authenticated:/account/{id}"}
    assert unknown == ["authenticated:/private"]


def test_surface_comparison_categorizes_change_and_does_not_call_missing_capture_removed():
    result = compare_surfaces(
        {"anonymous:/same": "old", "anonymous:/gone": "old"},
        {"anonymous:/same": "new", "anonymous:/new": "new", "anonymous:/uncertain": "new"},
        ["anonymous:/uncertain"],
    )
    assert result == {
        "new": ["anonymous:/new"],
        "changed": ["anonymous:/same"],
        "unchanged": [],
        "unknown": ["anonymous:/gone", "anonymous:/uncertain"],
    }


def test_incremental_selection_uses_complete_route_dependencies_and_preserves_mandatory_cases():
    cases = [
        _case("changed", "/checkout", dependencies=["authenticated:/checkout"], complete=True),
        _case("critical", "/other", claims=["pay"], dependencies=["anonymous:/other"], complete=True),
        _case("security", "/other", category="security", dependencies=["anonymous:/other"], complete=True),
        _case("stable", "/help", dependencies=["anonymous:/help"], complete=True),
    ]
    spec = Spec(description="checkout", claims=[SpecClaim(id="pay", statement="Payments work", priority="critical")])
    decisions = select_cases(
        cases, spec, changed_surfaces=["authenticated:/checkout"], baseline_trusted=True,
    )
    assert [item["selected"] for item in decisions] == [True, True, True, False]
    assert [item["reason"] for item in decisions] == [
        "changed_dependency_surface",
        "critical_claim_always_run",
        "security_case_always_run",
        "dependencies_unchanged",
    ]


def test_unknown_impact_forces_full_retest_for_every_case():
    decisions = select_cases(
        [_case("case", "/changed"), _case("other", "/unchanged")],
        Spec(description="test"),
        changed_surfaces=["anonymous:/changed"],
        full_fallback_reasons=["deployment_impact_unknown"],
    )
    assert [item["reason"] for item in decisions] == [
        "unknown_impact_full_fallback", "unknown_impact_full_fallback",
    ]


def test_incomplete_dependency_metadata_forces_global_full_retest():
    decisions = select_cases(
        [_case("known", "/changed", dependencies=["anonymous:/changed"], complete=True),
         _case("unknown", "/unchanged")],
        Spec(description="test"),
        changed_surfaces=["anonymous:/changed"],
        baseline_trusted=True,
    )
    assert all(item["selected"] for item in decisions)
    assert all(item["reason"] == "unknown_impact_full_fallback" for item in decisions)
