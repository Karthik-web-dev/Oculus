from __future__ import annotations

import pytest
from oculus.reporter.exporters import report_markdown
from oculus.reporter.hypotheses import build_causal_hypothesis
from oculus_contracts.models import (
    BugReport,
    ConsoleEvent,
    Evidence,
    Finding,
    NetworkEvent,
    SourceMapManifest,
)
from pydantic import ValidationError


def _finding() -> Finding:
    return Finding(
        id="finding-1", oracle_id="http-status", symptom_signature="server-error",
        confidence=0.9, evidence_ref="artifacts/case-1/evidence.json",
        actual="GET /api/items returned HTTP 500",
    )


def test_hypothesis_labels_network_evidence_and_never_claims_confirmation():
    evidence = Evidence(network=[NetworkEvent(url="https://app.test/api/items", status=500)])
    result = build_causal_hypothesis(_finding(), evidence)
    assert result.status == "hypothesis"
    assert result.confidence == 0.55
    assert result.supporting_evidence == ["network:0 observed HTTP 500 for GET https://app.test/api/items"]
    assert result.source_location_status == "unavailable"
    report = BugReport(
        id="bug-1", severity="P2", title="Items endpoint fails", category="server_error",
        expected="Items load", actual="HTTP 500", evidence=evidence,
        causal_hypothesis=result,
    )
    markdown = report_markdown(report)
    assert "Likely cause hypothesis" in markdown
    assert "Hypothesis only, 55% confidence" in markdown
    assert "Supporting: network:0 observed HTTP 500" in markdown


def test_source_map_location_requires_exact_deployment_and_revision():
    manifest = SourceMapManifest(
        deployment_id="dep-a", source_revision="rev-a",
        entries=[{
            "bundle_file": "assets/app.js", "generated_line": 42,
            "source_file": "src/components/list.tsx", "source_line": 19,
        }],
    )
    evidence = Evidence(console=[ConsoleEvent(
        level="error", message="TypeError at https://app.test/assets/app.js:42:7",
    )])
    mapped = build_causal_hypothesis(
        _finding(), evidence, source_map_manifest=manifest,
        deployment_id="dep-a", source_revision="rev-a",
    )
    assert mapped.source_location_status == "matched"
    assert mapped.source_location.model_dump() == {"file": "src/components/list.tsx", "line": 19, "column": None}
    stale = build_causal_hypothesis(
        _finding(), evidence, source_map_manifest=manifest,
        deployment_id="dep-b", source_revision="rev-a",
    )
    assert stale.source_location is None
    assert stale.source_location_status == "unavailable"


def test_source_maps_reject_path_traversal_and_ambiguous_frames():
    with pytest.raises(ValidationError, match="traverse"):
        SourceMapManifest(
            deployment_id="dep-a", source_revision="rev-a",
            entries=[{
                "bundle_file": "assets/app.js", "generated_line": 1,
                "source_file": "../../secrets.py", "source_line": 1,
            }],
        )
    manifest = SourceMapManifest(
        deployment_id="dep-a", source_revision="rev-a",
        entries=[
            {"bundle_file": "app.js", "generated_line": 42, "source_file": "a.ts", "source_line": 1},
            {"bundle_file": "app.js", "generated_line": 42, "source_file": "b.ts", "source_line": 2},
        ],
    )
    evidence = Evidence(console=[ConsoleEvent(
        level="error", message="Error at https://app.test/app.js:42:7",
    )])
    result = build_causal_hypothesis(
        _finding(), evidence, source_map_manifest=manifest,
        deployment_id="dep-a", source_revision="rev-a",
    )
    assert result.source_location is None
    assert result.source_location_status == "unavailable"
