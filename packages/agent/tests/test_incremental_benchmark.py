from __future__ import annotations

import pytest
from oculus.incremental import score_incremental


def test_incremental_benchmark_with_missed_finding_withholds_savings_claim():
    result = score_incremental({
        "full_case_ids": ["a", "b", "c", "d"],
        "selected_case_ids": ["a", "b"],
        "full_detected_bug_ids": ["bug-1", "bug-2"],
        "incremental_detected_bug_ids": ["bug-1"],
        "same_deployment": True,
    })

    assert result["observed_case_savings_fraction"] == 0.5
    assert result["case_savings_fraction"] is None
    assert result["savings_claim_eligible"] is False
    assert result["detection_recall_vs_full"] == 0.5
    assert result["missed_bug_ids"] == ["bug-2"]


def test_incremental_benchmark_rejects_unknown_selected_cases():
    with pytest.raises(ValueError, match="subset"):
        score_incremental({"full_case_ids": ["a"], "selected_case_ids": ["b"]})


def test_incremental_benchmark_claim_requires_detection_and_deployment_parity():
    result = score_incremental({
        "full_case_ids": ["a", "b"], "selected_case_ids": ["a"],
        "full_detected_bug_ids": ["bug-1"], "incremental_detected_bug_ids": ["bug-1"],
        "same_deployment": True,
    })
    assert result["detection_parity"] is True
    assert result["case_savings_fraction"] == 0.5
    assert result["savings_claim_eligible"] is True


def test_incremental_benchmark_missing_reference_or_zero_cases_keeps_metrics_unknown():
    missing = score_incremental({"full_case_ids": ["a"], "selected_case_ids": []})
    empty = score_incremental({
        "full_case_ids": [], "selected_case_ids": [],
        "full_detected_bug_ids": [], "incremental_detected_bug_ids": [], "same_deployment": True,
    })
    assert missing["detection_recall_vs_full"] is None
    assert missing["case_savings_fraction"] is None
    assert empty["observed_case_savings_fraction"] is None
    assert "full_case_denominator_is_zero" in empty["savings_claim_reasons"]
