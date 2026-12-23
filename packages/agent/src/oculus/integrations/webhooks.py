"""Signature and event validation for tracker-to-Oculus callbacks."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Mapping
from typing import Any
from uuid import UUID

_SHA256_SIGNATURE = re.compile(r"^sha256=([0-9a-f]{64})$")
_HEX_SIGNATURE = re.compile(r"^[0-9a-f]{64}$")
_JIRA_RESOLVED_NAMES = frozenset({"resolved", "done", "closed", "complete", "completed"})
_LINEAR_RESOLVED_NAMES = frozenset({"resolved", "done", "closed", "complete", "completed"})


def _timestamp_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed < 1_000_000_000_000 or parsed > 9_999_999_999_999:
        return None
    return parsed


def verify_jira_webhook(secret: str, signature: str | None, body: bytes) -> bool:
    """Verify Jira's X-Hub-Signature HMAC over the exact raw request body."""
    if not secret or not isinstance(signature, str):
        return False
    match = _SHA256_SIGNATURE.fullmatch(signature.strip())
    if match is None:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(match.group(1), expected)


def parse_jira_resolution_event(body: bytes, *, now_ms: int | None = None, max_skew_ms: int = 300_000):
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, Mapping) or value.get("webhookEvent") != "jira:issue_updated":
        return None
    timestamp = _timestamp_ms(value.get("timestamp"))
    current = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if timestamp is None or max_skew_ms < 1 or abs(current - timestamp) > max_skew_ms:
        raise ValueError("Jira webhook timestamp is missing or stale")
    issue = value.get("issue")
    if not isinstance(issue, Mapping):
        return None
    issue_id = str(issue.get("id") or "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,19}", issue_id):
        return None
    fields = issue.get("fields")
    status = fields.get("status") if isinstance(fields, Mapping) else None
    if not isinstance(status, Mapping):
        return None
    category = status.get("statusCategory")
    category_key = str(category.get("key") or "").lower() if isinstance(category, Mapping) else ""
    name = " ".join(str(status.get("name") or "").lower().split())
    if category_key != "done" and name not in _JIRA_RESOLVED_NAMES:
        return None
    changelog = value.get("changelog")
    items = changelog.get("items") if isinstance(changelog, Mapping) else None
    if not isinstance(items, list) or not any(
        isinstance(item, Mapping) and str(item.get("field") or "").lower() == "status"
        for item in items
    ):
        return None
    changelog_id = str(changelog.get("id") or "").strip()
    delivery_id = f"jira:{issue_id}:{changelog_id}" if changelog_id else (
        f"jira:{issue_id}:{timestamp}:{hashlib.sha256(body).hexdigest()}"
    )
    return {"delivery_id": delivery_id[:200], "external_issue_id": issue_id}


def verify_linear_webhook(secret: str, signature: str | None, body: bytes) -> bool:
    """Verify Linear's hex HMAC-SHA256 signature over the exact raw body."""
    if not secret or not isinstance(signature, str) or not _HEX_SIGNATURE.fullmatch(signature.strip()):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature.strip(), expected)


def parse_linear_resolution_event(
    body: bytes, delivery_id: str | None, *, now_ms: int | None = None, max_skew_ms: int = 60_000,
):
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, Mapping) or value.get("type") != "Issue" or value.get("action") != "update":
        return None
    timestamp = _timestamp_ms(value.get("webhookTimestamp"))
    current = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if timestamp is None or max_skew_ms < 1 or abs(current - timestamp) > max_skew_ms:
        raise ValueError("Linear webhook timestamp is missing or stale")
    if not isinstance(delivery_id, str):
        return None
    try:
        canonical_delivery = str(UUID(delivery_id))
    except (ValueError, AttributeError):
        return None
    data = value.get("data")
    state = data.get("state") if isinstance(data, Mapping) else None
    issue_id = str(data.get("id") or "").strip() if isinstance(data, Mapping) else ""
    try:
        issue_id = str(UUID(issue_id))
    except (ValueError, AttributeError):
        return None
    if not isinstance(state, Mapping):
        return None
    state_type = str(state.get("type") or "").lower()
    state_name = " ".join(str(state.get("name") or "").lower().split())
    # Linear's workflow type is authoritative when present. A mismatched name
    # must not turn an in-progress issue into a verification request.
    if state_type:
        if state_type != "completed":
            return None
    elif state_name not in _LINEAR_RESOLVED_NAMES:
        return None
    previous = value.get("updatedFrom")
    if isinstance(previous, Mapping) and previous.get("stateId") == state.get("id"):
        return None
    return {"delivery_id": canonical_delivery, "external_issue_id": issue_id.lower()}
