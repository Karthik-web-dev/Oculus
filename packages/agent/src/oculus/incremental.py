"""Conservative surface comparison and explainable dependency-aware selection."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from urllib.parse import urlsplit

from oculus_contracts.models import AppGraphNode, Spec, TestCase

FINGERPRINT_VERSION = 1
TEST_PLAN_SCHEMA_VERSION = 2
_UUID_SEGMENT = re.compile(r"^[0-9a-f]{8}-[0-9a-f-]{27,}$", re.IGNORECASE)
_INTEGER_SEGMENT = re.compile(r"^\d+$")


def normalize_route(url: str) -> str:
    """Normalize a route path while preserving meaningful static segments."""
    path = urlsplit(url).path or "/"
    segments = [
        "{id}" if _UUID_SEGMENT.fullmatch(part) or _INTEGER_SEGMENT.fullmatch(part) else part
        for part in path.split("/")
    ]
    normalized = "/".join(segments)
    return normalized if normalized.startswith("/") else f"/{normalized}"


def fingerprint_surfaces(nodes: list[AppGraphNode]) -> tuple[dict[str, str], list[str]]:
    """Return versioned route/auth fingerprints and keys whose captures are incomplete."""
    grouped: dict[str, list[str]] = defaultdict(list)
    unknown: set[str] = set()
    for node in nodes:
        key = surface_key(node.url, node.authenticated)
        if not node.captured:
            unknown.add(key)
            continue
        # The Explorer's state signature already hashes its normalized accessibility
        # snapshot and semantic controls. Keep the version in this outer envelope so
        # future normalization changes invalidate old fingerprints.
        grouped[key].append(node.signature)
    fingerprints = {
        key: hashlib.sha256(json.dumps(
            {"version": FINGERPRINT_VERSION, "states": sorted(signatures)},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        for key, signatures in grouped.items() if key not in unknown
    }
    return fingerprints, sorted(unknown)


def stable_fingerprint(value: object) -> str:
    """Hash deterministic JSON so persisted plans can validate exact compatibility."""
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


def spec_fingerprint(spec: object) -> str:
    return stable_fingerprint(spec)


def surface_set_fingerprint(fingerprints: dict[str, str], unknown: list[str]) -> str:
    return stable_fingerprint({
        "version": FINGERPRINT_VERSION,
        "fingerprints": fingerprints,
        "unknown": sorted(unknown),
    })


def surface_key(url: str, authenticated: bool) -> str:
    role = "authenticated" if authenticated else "anonymous"
    return f"{role}:{normalize_route(url)}"


def compare_surfaces(
    previous: dict[str, str],
    current: dict[str, str],
    unknown: list[str] | None = None,
) -> dict[str, list[str]]:
    """Classify observable routes without treating missing captures as removals."""
    uncertain = set(unknown or [])
    return {
        "new": sorted(key for key in current.keys() - previous.keys() if key not in uncertain),
        "changed": sorted(key for key in current.keys() & previous.keys()
                          if current[key] != previous[key] and key not in uncertain),
        "unchanged": sorted(key for key in current.keys() & previous.keys()
                            if current[key] == previous[key] and key not in uncertain),
        "unknown": sorted(uncertain | (previous.keys() - current.keys())),
    }


def select_cases(
    cases: list[TestCase],
    spec: Spec,
    *,
    changed_surfaces: list[str] | None = None,
    full_fallback_reasons: list[str] | None = None,
    baseline_trusted: bool = False,
) -> list[dict[str, object]]:
    """Select changed dependencies only when baseline and dependency evidence are complete."""
    changed = set(changed_surfaces or [])
    fallback = list(dict.fromkeys(full_fallback_reasons or []))
    if not baseline_trusted and "baseline_not_trusted" not in fallback:
        fallback.append("baseline_not_trusted")
    if not fallback and any(not case.dependencies_complete or not case.dependency_surfaces for case in cases):
        fallback.append("test_dependency_metadata_incomplete")
    critical_claims = {claim.id for claim in spec.claims if claim.priority == "critical"}
    decisions = []
    for case in cases:
        if fallback:
            reason = "unknown_impact_full_fallback"
            selected = True
        elif case.category == "security":
            reason = "security_case_always_run"
            selected = True
        elif critical_claims.intersection(case.claim_ids):
            reason = "critical_claim_always_run"
            selected = True
        elif changed.intersection(case.dependency_surfaces):
            reason = "changed_dependency_surface"
            selected = True
        else:
            reason = "dependencies_unchanged"
            selected = False
        decisions.append({"test_id": case.id, "selected": selected, "reason": reason})
    return decisions


def score_incremental(payload: dict[str, object]) -> dict[str, object]:
    """Measure observed execution and gate savings claims on detection and deployment parity."""
    full_case_values = payload.get("full_case_ids", [])
    selected_case_values = payload.get("selected_case_ids", [])
    if (
        not isinstance(full_case_values, list) or not all(isinstance(item, str) for item in full_case_values)
        or not isinstance(selected_case_values, list)
        or not all(isinstance(item, str) for item in selected_case_values)
    ):
        raise ValueError("full_case_ids and selected_case_ids must be lists of strings")
    full_cases = set(full_case_values)
    selected_cases = set(selected_case_values)
    if not selected_cases <= full_cases:
        raise ValueError("selected_case_ids must be a subset of full_case_ids")
    full_bug_values = payload.get("full_detected_bug_ids")
    incremental_bug_values = payload.get("incremental_detected_bug_ids")
    detection_available = (
        isinstance(full_bug_values, list) and all(isinstance(item, str) for item in full_bug_values)
        and isinstance(incremental_bug_values, list)
        and all(isinstance(item, str) for item in incremental_bug_values)
    )
    full_bugs = set(full_bug_values) if detection_available else set()
    incremental_bugs = set(incremental_bug_values) if detection_available else set()
    missed_bugs = sorted(full_bugs - incremental_bugs)
    retained_bugs = len(full_bugs.intersection(incremental_bugs))
    case_fraction = len(selected_cases) / len(full_cases) if full_cases else None
    observed_savings = 1 - case_fraction if case_fraction is not None else None
    parity = not missed_bugs if detection_available else None
    same_deployment = payload.get("same_deployment") is True
    eligible = bool(parity is True and same_deployment and observed_savings is not None)
    reasons = []
    if not detection_available:
        reasons.append("detection_reference_missing")
    elif not parity:
        reasons.append("detection_parity_not_established")
    if not same_deployment:
        reasons.append("deployment_identity_not_comparable")
    if observed_savings is None:
        reasons.append("full_case_denominator_is_zero")
    return {
        "full_case_count": len(full_cases),
        "selected_case_count": len(selected_cases),
        "case_execution_fraction": case_fraction,
        "observed_case_savings_fraction": observed_savings,
        "case_savings_fraction": observed_savings if eligible else None,
        "savings_claim_eligible": eligible,
        "savings_claim_reasons": reasons,
        "detection_data_available": detection_available,
        "detection_parity": parity,
        "full_detected_bug_count": len(full_bugs) if detection_available else None,
        "incremental_detected_bug_count": len(incremental_bugs) if detection_available else None,
        "detection_recall_vs_full": (
            1.0 if not full_bugs else retained_bugs / len(full_bugs)
        ) if detection_available else None,
        "missed_bug_ids": missed_bugs if detection_available else None,
    }
