"""Findings derived from explicit, recorded axe-core accessibility audits."""

from __future__ import annotations

from oculus_contracts.models import Finding

from .common import Execution, make_finding


class AccessibilityOracle:
    oracle_id = "accessibility-audit"

    def evaluate(self, execution: Execution) -> list[Finding]:
        findings: list[Finding] = []
        evidence = execution.result.evidence
        step_index = next(
            (index for index, step in enumerate(evidence.steps) if step.action == "assert_accessibility"), None
        )
        for audit in evidence.accessibility_audits:
            for violation in audit.violations:
                target = violation.targets[0] if violation.targets else ""
                signal = f"{audit.page_path}|{violation.rule_id}|{target}"
                impact = violation.impact or "unspecified impact"
                target_summary = ", ".join(violation.targets[:5])
                actual = (
                    f"axe-core rule {violation.rule_id} ({impact}) reported {violation.target_count} affected node(s)"
                    + (f" at {target_summary}" if target_summary else "")
                    + f" on {audit.page_path}."
                )
                findings.append(make_finding(
                    execution,
                    oracle_id=self.oracle_id,
                    normalized_signal=signal,
                    step_index=step_index,
                    expected=f"No axe-core {violation.rule_id} accessibility violations on {audit.page_path}.",
                    actual=actual,
                    affected_path=audit.page_path,
                    confidence=0.95 if audit.complete else 0.85,
                ))
        return findings
