"""Bounded axe-core audits with privacy-safe, typed results."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from importlib.resources import files
from time import monotonic
from urllib.parse import urlsplit

from oculus_contracts.models import AccessibilityAudit, AccessibilityViolation
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

AXE_CORE_VERSION = "4.14.1"
_MAX_VIOLATIONS = 200
_MAX_TARGETS_PER_RULE = 20
_MAX_TARGET_LENGTH = 200
_SAFE_TARGET = re.compile(r"[^A-Za-z0-9_#.*>+~:\-\[\]='\"()\s]")
_EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b")
_RUN_ONLY_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa", "best-practice"]


class AccessibilityAuditError(RuntimeError):
    """The automated audit could not produce a trustworthy result."""


def _clean(value: object, *, limit: int, redact: Callable[[str | None], str | None]) -> str:
    text = str(value or "").replace("\x00", " ").strip()
    redacted = redact(text) or ""
    return redacted[:limit]


def _target(value: object, redact: Callable[[str | None], str | None]) -> str | None:
    if not isinstance(value, str):
        return None
    target = _clean(value, limit=_MAX_TARGET_LENGTH, redact=redact)
    target = _EMAIL.sub("[redacted]", target)
    target = _UUID.sub(":id", target)
    target = _SAFE_TARGET.sub("?", target)
    return target or None


def _safe_page_path(value: str, redact: Callable[[str | None], str | None]) -> str:
    path = _clean(value, limit=500, redact=redact) or "/"
    path = _EMAIL.sub(":value", path)
    path = _UUID.sub(":id", path)
    path = re.sub(r"(?<=/)\d+(?=/|$)", ":id", path)
    return path[:500]


async def audit_accessibility(
    page: Page,
    *,
    timeout_ms: int,
    redact: Callable[[str | None], str | None] = lambda value: value,
) -> AccessibilityAudit:
    """Run WCAG A/AA and best-practice axe rules on the current page.

    Page text, markup, and field values are intentionally not retained. Axe target
    selectors are bounded and passed through the evidence redactor.
    """
    if page.is_closed():
        raise AccessibilityAuditError("The browser page is closed")
    if timeout_ms < 100 or timeout_ms > 120_000:
        raise ValueError("Accessibility audit timeout must be between 100 and 120000 ms")

    asset = files("oculus").joinpath("evidence", "vendor", f"axe-core-{AXE_CORE_VERSION}.min.js")
    started = monotonic()
    try:
        async with asyncio.timeout(timeout_ms / 1000):
            await page.add_script_tag(path=str(asset))
            result = await page.evaluate(
                """async (tags) => {
                    const result = await window.axe.run(
                        { include: [document], exclude: [
                            '[data-oculus-agent]', '[data-oculus-injected]',
                            '[data-oculus-overlay]', '#oculus-agent-overlay'
                        ] },
                        { runOnly: { type: 'tag', values: tags } }
                    );
                    return {
                        version: String(window.axe.version || ''),
                        violations: result.violations,
                        incomplete: result.incomplete
                    };
                }""",
                _RUN_ONLY_TAGS,
            )
    except TimeoutError as exc:
        raise AccessibilityAuditError("axe-core audit exceeded its time limit") from exc
    except PlaywrightError as exc:
        raise AccessibilityAuditError(f"axe-core could not inspect this page: {type(exc).__name__}") from exc
    except Exception as exc:
        raise AccessibilityAuditError(f"axe-core returned an invalid audit result: {type(exc).__name__}") from exc

    if not isinstance(result, dict) or not isinstance(result.get("violations"), list):
        raise AccessibilityAuditError("axe-core returned an invalid audit result")
    version = str(result.get("version") or "")
    if version != AXE_CORE_VERSION:
        raise AccessibilityAuditError("The loaded axe-core version does not match the pinned audit version")

    violations: list[AccessibilityViolation] = []
    for item in result["violations"][:_MAX_VIOLATIONS]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        nodes = item.get("nodes") if isinstance(item.get("nodes"), list) else []
        targets: list[str] = []
        for node in nodes[:_MAX_TARGETS_PER_RULE]:
            selectors = node.get("target") if isinstance(node, dict) else None
            if not isinstance(selectors, list):
                continue
            for selector in selectors[:4]:
                safe = _target(selector, redact)
                if safe and safe not in targets:
                    targets.append(safe)
                if len(targets) >= _MAX_TARGETS_PER_RULE:
                    break
            if len(targets) >= _MAX_TARGETS_PER_RULE:
                break
        impact = item.get("impact")
        if impact not in {"minor", "moderate", "serious", "critical"}:
            impact = None
        help_url = item.get("helpUrl")
        if not isinstance(help_url, str) or not help_url.startswith("https://dequeuniversity.com/"):
            help_url = None
        violations.append(AccessibilityViolation(
            rule_id=_clean(item["id"], limit=120, redact=redact) or "unknown-rule",
            impact=impact,
            description=_clean(item.get("description"), limit=400, redact=redact) or "axe-core rule violation",
            help=_clean(item.get("help"), limit=300, redact=redact),
            help_url=help_url,
            tags=sorted({
                _clean(tag, limit=80, redact=redact)
                for tag in item.get("tags", [])
                if isinstance(tag, str) and tag.strip()
            })[:32],
            targets=targets,
            target_count=len(nodes),
        ))

    incomplete_items = result.get("incomplete") if isinstance(result.get("incomplete"), list) else []
    incomplete_ids: list[str] = []
    incomplete_nodes = 0
    for item in incomplete_items[:100]:
        if not isinstance(item, dict):
            continue
        rule_id = item.get("id")
        if isinstance(rule_id, str) and rule_id.strip():
            incomplete_ids.append(_clean(rule_id, limit=120, redact=redact))
        nodes = item.get("nodes")
        if isinstance(nodes, list):
            incomplete_nodes += len(nodes)

    page_path = _safe_page_path(urlsplit(page.url).path or "/", redact)
    return AccessibilityAudit(
        engine_version=version,
        page_path=page_path,
        complete=len(incomplete_items) == 0,
        duration_ms=max(0, int((monotonic() - started) * 1000)),
        violations=violations,
        incomplete_rule_ids=sorted(set(incomplete_ids)),
        incomplete_node_count=incomplete_nodes,
    )
