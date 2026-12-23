from __future__ import annotations

from dataclasses import replace

from oculus.browser.session import BrowserSessionFactory
from oculus.oracles import AccessibilityOracle, Execution
from oculus.perception.accessibility_audit import (
    _safe_page_path,
    _target,
    audit_accessibility,
)
from oculus.state.test_case import TestCase
from oculus.supervisor.live_components import LivePlaybook
from oculus_contracts.models import (
    AccessibilityAudit,
    AccessibilityViolation,
    AppGraph,
    AppGraphNode,
    Evidence,
    TestResult,
)


async def test_axe_reports_a_real_violation_and_keeps_output_bounded(tmp_path):
    async with BrowserSessionFactory(artifact_dir=tmp_path) as factory:
        session, _ = await factory.new_context("chromium")
        try:
            await session.page.set_content(
                '<html lang="en"><head><title>Audit</title></head><body><main><img src="missing.png"></main></body></html>'
            )
            audit = await audit_accessibility(session.page, timeout_ms=30000)
            assert audit.engine_version == "4.14.1"
            assert any(item.rule_id == "image-alt" for item in audit.violations)
            assert all(len(target) <= 200 for item in audit.violations for target in item.targets)
            assert all(item.target_count >= len(item.targets) for item in audit.violations)
        finally:
            await session.close()


async def test_axe_clean_page_is_complete_and_oculus_overlay_is_excluded(tmp_path):
    async with BrowserSessionFactory(artifact_dir=tmp_path) as factory:
        session, _ = await factory.new_context("chromium")
        try:
            await session.page.set_content("""<!doctype html><html lang="en"><head><title>Clean</title></head>
              <body><main><h1>Accessible</h1><button>Save</button>
              <div data-oculus-agent><img src="missing-overlay.png"></div></main></body></html>""")
            audit = await audit_accessibility(session.page, timeout_ms=30000)
            assert audit.complete
            assert not audit.violations
        finally:
            await session.close()


async def test_axe_incomplete_regions_are_not_reported_as_clean(monkeypatch, tmp_path):
    async with BrowserSessionFactory(artifact_dir=tmp_path) as factory:
        session, _ = await factory.new_context("chromium")
        try:
            await session.page.set_content("<html><body><main>fixture</main></body></html>")

            async def incomplete_result(_script, _tags):
                return {
                    "version": "4.14.1",
                    "violations": [],
                    "incomplete": [{"id": "frame-content", "nodes": [{}]}],
                }

            monkeypatch.setattr(session.page, "evaluate", incomplete_result)
            audit = await audit_accessibility(session.page, timeout_ms=30000)
            assert not audit.complete
            assert audit.incomplete_rule_ids == ["frame-content"]
            assert audit.incomplete_node_count == 1
        finally:
            await session.close()


def test_accessibility_oracle_uses_rule_and_route_evidence():
    case = TestCase(
        id="a11y-home", journey="Audit home", description="Check accessibility",
        steps=[{"action": "assert_accessibility"}],
    )
    audit = AccessibilityAudit(
        engine_version="4.14.1", page_path="/", complete=True, duration_ms=10,
        violations=[AccessibilityViolation(
            rule_id="image-alt", impact="critical", description="Images must have alternate text",
            tags=["wcag2a"], targets=["img.hero"], target_count=1,
        )],
    )
    result = TestResult(
        test_id=case.id, verdict="FAIL", duration_ms=10,
        evidence=Evidence(
            steps=case.steps, failure_kind="assertion", failed_step_index=0,
            accessibility_audits=[audit],
        ),
    )
    findings = AccessibilityOracle().evaluate(Execution(test_case=case, result=result))
    assert len(findings) == 1
    assert findings[0].oracle_id == "accessibility-audit"
    assert findings[0].affected_paths == ["/"]
    assert "image-alt" in findings[0].actual


def test_accessibility_cases_are_opt_in_public_deduplicated_and_bounded(monkeypatch):
    from oculus import config

    graph = AppGraph(nodes=[
        AppGraphNode(id="home", url="http://example.test/", signature="a"),
        AppGraphNode(id="same-home", url="http://example.test/#top", signature="b"),
        AppGraphNode(id="query", url="http://example.test/search?q=secret", signature="c"),
        AppGraphNode(id="private", url="http://example.test/account", signature="d", authenticated=True),
        AppGraphNode(id="external", url="https://elsewhere.test/", signature="e"),
        AppGraphNode(id="help", url="http://example.test/help", signature="f"),
    ])
    playbook = LivePlaybook()
    playbook.set_app_graph(graph)
    monkeypatch.setattr(config, "settings", replace(
        config.settings, accessibility_audit_enabled=False, accessibility_audit_max_pages=1,
    ))
    assert playbook.accessibility_cases(remaining_case_budget=5) == []

    monkeypatch.setattr(config, "settings", replace(config.settings, accessibility_audit_enabled=True))
    cases = playbook.accessibility_cases(remaining_case_budget=1)
    assert len(cases) == 1
    assert cases[0].steps[-1].action == "assert_accessibility"
    assert "secret" not in cases[0].steps[0].value
    assert playbook.accessibility_cases(remaining_case_budget=0) == []


def test_accessibility_evidence_redacts_personal_identifiers():
    secret_email = "person@example.test"
    target = _target(f'[id="{secret_email}"]', lambda value: value.replace(secret_email, "***"))
    assert target is not None and secret_email not in target
    assert _safe_page_path("/users/2483/person@example.test", lambda value: value) == "/users/:id/:value"
