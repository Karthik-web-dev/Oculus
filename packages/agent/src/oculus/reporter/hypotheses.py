"""Deterministic, evidence-labelled causal hints for accepted reports."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from oculus_contracts.models import (
    CausalHypothesis,
    Evidence,
    Finding,
    SourceLocation,
    SourceMapManifest,
)

_STACK_FRAME = re.compile(r"(?P<file>(?:https?://[^\s)]+/)?[^\s():]+\.(?:js|mjs|cjs|ts|tsx)):(?P<line>\d+):(?P<column>\d+)")


def _source_location(
    finding: Finding,
    evidence: Evidence,
    manifest: SourceMapManifest | None,
    deployment_id: str | None,
    source_revision: str | None,
) -> SourceLocation | None:
    if (manifest is None or not deployment_id or not source_revision
            or manifest.deployment_id != deployment_id
            or manifest.source_revision != source_revision):
        return None
    messages = [item.message for item in evidence.console]
    messages.append(finding.actual)
    locations: set[tuple[str, int, int | None]] = set()
    for message in messages:
        for frame in _STACK_FRAME.finditer(message):
            generated_file = frame.group("file").split("?", 1)[0]
            generated_path = PurePosixPath(urlsplit(generated_file).path or generated_file).as_posix()
            line = int(frame.group("line"))
            column = int(frame.group("column"))
            candidates = [
                entry for entry in manifest.entries
                if entry.generated_line == line
                and generated_path.endswith(f"/{entry.bundle_file}")
            ]
            eligible = [entry for entry in candidates
                        if entry.generated_column is None or entry.generated_column <= column]
            mapped_columns = [entry.generated_column for entry in eligible if entry.generated_column is not None]
            if mapped_columns:
                nearest_column = max(mapped_columns)
                eligible = [entry for entry in eligible if entry.generated_column == nearest_column]
            for entry in eligible:
                locations.add((entry.source_file, entry.source_line, entry.source_column))
    if len(locations) != 1:
        return None
    source_file, line, column = next(iter(locations))
    return SourceLocation(file=source_file, line=line, column=column)


def build_causal_hypothesis(
    finding: Finding,
    evidence: Evidence,
    *,
    source_map_manifest: SourceMapManifest | None = None,
    deployment_id: str | None = None,
    source_revision: str | None = None,
) -> CausalHypothesis:
    """Summarize the strongest direct signals without asserting a confirmed cause."""
    supporting: list[str] = []
    contradicting: list[str] = []
    failed_network = [
        (index, event) for index, event in enumerate(evidence.network)
        if event.status is not None and event.status >= 400
    ]
    console_errors = [
        (index, event) for index, event in enumerate(evidence.console)
        if event.level == "error"
    ]
    for index, event in failed_network[:4]:
        parts = urlsplit(event.url)
        host = parts.hostname or "[invalid-host]"
        try:
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            port = ""
        safe_url = f"{parts.scheme}://{host}{port}{parts.path}"[:160]
        supporting.append(f"network:{index} observed HTTP {event.status} for {event.method} {safe_url}")
    for index, event in console_errors[:4]:
        supporting.append(f"console:{index} observed {event.message[:180]}")
    for index, event in enumerate(evidence.network):
        if event.status is not None and 200 <= event.status < 400 and len(contradicting) < 3:
            contradicting.append(f"network:{index} completed with HTTP {event.status}")
    if failed_network:
        explanation = (
            "A failed HTTP response is a plausible contributor to the reported behavior. "
            "The response and its relationship to the user-visible symptom need code review."
        )
        confidence = 0.55 if len(failed_network) == 1 else 0.7
    elif console_errors:
        explanation = (
            "A browser console error is a plausible contributor to the reported behavior. "
            "The error may be incidental and needs code review."
        )
        confidence = 0.45
    else:
        explanation = (
            "The captured browser evidence does not isolate a technical cause. "
            "Treat this as a low-confidence lead for investigation."
        )
        confidence = 0.2
    location = _source_location(
        finding, evidence, source_map_manifest, deployment_id, source_revision,
    )
    if location is not None:
        supporting.append(f"source-map: mapped stack frame to {location.file}:{location.line}")
    return CausalHypothesis(
        explanation=explanation,
        confidence=confidence,
        supporting_evidence=supporting[:8],
        contradicting_evidence=contradicting[:8],
        source_location=location,
        source_location_status="matched" if location is not None else "unavailable",
    )
