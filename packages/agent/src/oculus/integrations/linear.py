"""Bounded Linear GraphQL issue synchronization with create reconciliation."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx


class LinearDeliveryError(RuntimeError):
    permanent = False
    retry_after_seconds = 0

    def __init__(self, message: str, *, permanent: bool = False, retry_after_seconds: int = 0):
        super().__init__(message)
        self.safe_message = message
        self.permanent = permanent
        self.retry_after_seconds = max(0, retry_after_seconds)


class RetryableLinearError(LinearDeliveryError):
    pass


class PermanentLinearError(LinearDeliveryError):
    def __init__(self, message: str):
        super().__init__(message, permanent=True)


class AmbiguousLinearCreateError(RetryableLinearError):
    """The create may have succeeded, so only reconciliation is safe next."""


_IDENTIFIER = re.compile(r"^[A-Z][A-Z0-9]{1,9}-[1-9][0-9]{0,8}$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$")
_API_URL = "https://api.linear.app/graphql"


def validate_linear_team_id(team_id: str) -> str:
    value = team_id.strip() if isinstance(team_id, str) else ""
    if not _UUID.fullmatch(value):
        raise ValueError("Linear team ID must be a UUID")
    return value


def _text(value: Any, limit: int = 500) -> str:
    if value is None or isinstance(value, (Mapping, list, tuple, set)):
        return ""
    return " ".join(str(value).split())[:limit]


def _marker(bug_id: str) -> str:
    value = _text(bug_id, 80).lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", value):
        raise PermanentLinearError("Oculus bug ID cannot be represented as a Linear marker")
    return f"<!-- oculus-bug-{value} -->"


def _description(bug: Mapping[str, Any], marker: str) -> str:
    lines = [
        marker,
        f"Oculus bug ID: {_text(bug.get('id'), 80)}",
        f"Application: {_text(bug.get('application_name'), 120)}",
        f"Severity: {_text(bug.get('severity'), 16)}",
        f"Category: {_text(bug.get('category'), 80)}",
        f"Current Oculus state: {_text(bug.get('status'), 32)}",
        f"Occurrences: {_text(bug.get('occurrence_count'), 16)}",
    ]
    return "\n\n".join(lines)[:4000]


def _priority(bug: Mapping[str, Any]) -> int:
    """Map Oculus P0–P3 severity to Linear's native priority scale 1–4."""
    return {"P0": 1, "P1": 2, "P2": 3, "P3": 4}.get(_text(bug.get("severity"), 16).upper(), 3)


def _valid_issue_url(url: str, identifier: str) -> bool:
    parsed = urlsplit(url)
    parts = parsed.path.strip("/").split("/")
    try:
        issue_index = parts.index("issue")
    except ValueError:
        return False
    return (
        parsed.scheme == "https" and parsed.hostname == "linear.app"
        and parsed.username is None and parsed.password is None
        and not parsed.query and not parsed.fragment
        and issue_index in {0, 1}
        and len(parts) in {issue_index + 2, issue_index + 3}
        and parts[issue_index + 1] == identifier
        and all(parts)
    )


class LinearCloudAdapter:
    """Issue adapter for a single Linear team. Secrets and provider errors stay private."""

    def __init__(
        self, api_key: str, team_id: str, *, client: Any | None = None, timeout_s: float = 8.0,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip() or len(api_key) > 4096:
            raise ValueError("Linear API key is required")
        if timeout_s <= 0 or timeout_s > 60:
            raise ValueError("Linear timeout must be between zero and sixty seconds")
        self._api_key = api_key.strip()
        self.team_id = validate_linear_team_id(team_id)
        self._client = client
        self._timeout_s = timeout_s

    async def _graphql(self, query: str, variables: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            if self._client is None:
                async with httpx.AsyncClient(timeout=self._timeout_s, follow_redirects=False) as client:
                    response = await client.post(
                        _API_URL, json={"query": query, "variables": variables},
                        headers={"Authorization": self._api_key, "Content-Type": "application/json"},
                    )
            else:
                response = await self._client.post(
                    _API_URL, json={"query": query, "variables": variables},
                    headers={"Authorization": self._api_key, "Content-Type": "application/json"},
                    follow_redirects=False, timeout=self._timeout_s,
                )
        except httpx.TransportError:
            raise RetryableLinearError("Linear transport request failed") from None
        retry_after = 0
        if response.status_code == 429:
            try:
                retry_after = max(0, int(response.headers.get("Retry-After", "0")))
            except (ValueError, TypeError):
                retry_after = 0
        if response.status_code == 429 or response.status_code == 408 or response.status_code >= 500:
            raise RetryableLinearError(
                f"Linear returned HTTP {response.status_code}", retry_after_seconds=retry_after,
            )
        if not 200 <= response.status_code < 300:
            raise PermanentLinearError(f"Linear returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except (ValueError, TypeError):
            raise PermanentLinearError("Linear returned invalid JSON") from None
        if not isinstance(payload, Mapping):
            raise PermanentLinearError("Linear returned an invalid GraphQL response")
        if payload.get("errors"):
            errors = payload["errors"]
            first = errors[0] if isinstance(errors, list) and errors else {}
            extensions = first.get("extensions", {}) if isinstance(first, Mapping) else {}
            code = _text(extensions.get("code"), 40).upper() if isinstance(extensions, Mapping) else ""
            if code in {"RATELIMITED", "RATE_LIMITED", "INTERNAL_SERVER_ERROR"}:
                raise RetryableLinearError("Linear GraphQL request was rate limited or temporarily unavailable")
            raise PermanentLinearError("Linear rejected the GraphQL request")
        data = payload.get("data")
        if not isinstance(data, Mapping):
            raise PermanentLinearError("Linear GraphQL response has no data")
        return data

    async def _find_issue(self, marker: str) -> dict[str, str] | None:
        data = await self._graphql(
            "query OculusFindIssue($query: String!) { issueSearch(query: $query) { id identifier url description } }",
            {"query": marker},
        )
        issues = data.get("issueSearch")
        if not isinstance(issues, list):
            raise RetryableLinearError("Linear issue reconciliation returned an invalid response")
        matches = [issue for issue in issues if isinstance(issue, Mapping) and marker in _text(issue.get("description"), 8000)]
        if len(matches) > 1:
            raise PermanentLinearError("Multiple Linear issues share the Oculus marker")
        return self._identity(matches[0]) if matches else None

    @staticmethod
    def _identity(value: Any) -> dict[str, str]:
        if not isinstance(value, Mapping):
            raise PermanentLinearError("Linear issue response is invalid")
        issue_id = _text(value.get("id"), 64)
        identifier = _text(value.get("identifier"), 32)
        url = _text(value.get("url"), 500)
        if (
            not _UUID.fullmatch(issue_id) or not _IDENTIFIER.fullmatch(identifier)
            or not _valid_issue_url(url, identifier)
        ):
            raise PermanentLinearError("Linear issue response is missing a valid identity")
        return {"id": issue_id, "key": identifier, "browse_url": url}

    async def sync_bug(
        self, bug: Mapping[str, Any], mapping: Mapping[str, Any], *, before_create: Any,
    ) -> dict[str, str]:
        marker = _marker(_text(bug.get("id"), 80))
        issue_id = _text(mapping.get("issue_id"), 64)
        identifier = _text(mapping.get("issue_key"), 32)
        if issue_id or identifier:
            if not _UUID.fullmatch(issue_id) or not _IDENTIFIER.fullmatch(identifier):
                raise PermanentLinearError("Stored Linear issue mapping is invalid")
            data = await self._graphql(
                "mutation OculusUpdateIssue($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success issue { id identifier url description } } }",
                {"id": issue_id, "input": {"title": f"[Oculus] {_text(bug.get('title'), 240) or 'Detected issue'}"[:255],
                                                "description": _description(bug, marker),
                                                "priority": _priority(bug)}},
            )
            result = data.get("issueUpdate")
            if not isinstance(result, Mapping) or result.get("success") is not True:
                raise RetryableLinearError("Linear issue update did not succeed")
            return self._identity(result.get("issue"))

        found = await self._find_issue(marker)
        if found:
            return found
        if bool(mapping.get("create_attempted")):
            raise RetryableLinearError("Linear create outcome remains uncertain; reconciliation will retry")
        before_create_result = before_create()
        if hasattr(before_create_result, "__await__"):
            await before_create_result
        try:
            data = await self._graphql(
                "mutation OculusCreateIssue($input: IssueCreateInput!) { issueCreate(input: $input) { success issue { id identifier url } } }",
                {"input": {"teamId": self.team_id,
                            "title": f"[Oculus] {_text(bug.get('title'), 240) or 'Detected issue'}"[:255],
                            "description": _description(bug, marker), "priority": _priority(bug)}},
            )
        except (RetryableLinearError, PermanentLinearError) as exc:
            if isinstance(exc, RetryableLinearError):
                raise AmbiguousLinearCreateError(
                    "Linear issue creation outcome is uncertain",
                    retry_after_seconds=exc.retry_after_seconds,
                ) from None
            raise
        result = data.get("issueCreate")
        if not isinstance(result, Mapping) or result.get("success") is not True:
            raise AmbiguousLinearCreateError("Linear issue creation outcome is uncertain")
        try:
            return self._identity(result.get("issue"))
        except PermanentLinearError:
            raise AmbiguousLinearCreateError("Linear issue creation outcome is uncertain") from None


def build_linear_delivery(adapter: LinearCloudAdapter, store: Any, team_id: str):
    """Bind Linear API calls to persisted latest bug state and external issue mappings."""
    async def deliver(payload: Mapping[str, Any]) -> None:
        application_id = _text(payload.get("application_id"), 80)
        bug_id = _text(payload.get("bug_id"), 80)
        if not application_id or not bug_id:
            raise PermanentLinearError("Linear sync payload is invalid")
        bug = await asyncio.to_thread(store.get_bug_for_external_issue, application_id, bug_id)
        if bug is None:
            raise PermanentLinearError("Oculus bug no longer exists")
        mapping = await asyncio.to_thread(
            store.reserve_issue_mapping, "linear", application_id, bug_id, team_id,
        )

        async def mark_create_attempted() -> None:
            await asyncio.to_thread(store.mark_issue_create_attempted, "linear", application_id, bug_id)

        try:
            issue = await adapter.sync_bug(bug, mapping, before_create=mark_create_attempted)
            await asyncio.to_thread(store.save_external_issue_mapping, "linear", application_id, bug_id, issue)
        except LinearDeliveryError as exc:
            await asyncio.to_thread(
                store.mark_external_mapping_error, "linear", application_id, bug_id, exc.safe_message,
            )
            raise

    return deliver
