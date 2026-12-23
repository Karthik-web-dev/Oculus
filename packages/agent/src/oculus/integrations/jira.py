"""Bounded Jira Cloud issue synchronization with duplicate-create reconciliation."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx


class JiraDeliveryError(RuntimeError):
    permanent = False
    retry_after_seconds = 0

    def __init__(self, safe_message: str, *, permanent: bool = False, retry_after_seconds: int = 0):
        super().__init__(safe_message)
        self.safe_message = safe_message
        self.permanent = permanent
        self.retry_after_seconds = max(0, retry_after_seconds)


class RetryableJiraError(JiraDeliveryError):
    pass


class PermanentJiraError(JiraDeliveryError):
    def __init__(self, safe_message: str):
        super().__init__(safe_message, permanent=True)


class AmbiguousJiraCreateError(RetryableJiraError):
    """A create might have succeeded, so the next attempt must reconcile first."""

    def __init__(self, safe_message: str, *, retry_after_seconds: int = 0):
        super().__init__(safe_message, retry_after_seconds=retry_after_seconds)


_LABEL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")


def validate_jira_base_url(base_url: str) -> str:
    if not isinstance(base_url, str):
        raise TypeError("Jira base URL must be an HTTPS Atlassian Cloud site")
    try:
        parsed = urlsplit(base_url.strip())
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Jira base URL must be an HTTPS Atlassian Cloud site") from exc
    hostname = (parsed.hostname or "").lower()
    site = hostname[:-len(".atlassian.net")] if hostname.endswith(".atlassian.net") else ""
    if (
        parsed.scheme != "https" or not site or "." in site or not re.fullmatch(r"[a-z0-9-]+", site)
        or parsed.username is not None or parsed.password is not None or port not in (None, 443)
        or parsed.path not in ("", "/") or parsed.query or parsed.fragment
    ):
        raise ValueError("Jira base URL must be an HTTPS Atlassian Cloud site")
    return f"https://{hostname}"


def _text(value: Any, limit: int = 500) -> str:
    if value is None or isinstance(value, (Mapping, list, tuple, set)):
        return ""
    return " ".join(str(value).split())[:limit]


def _description(bug: Mapping[str, Any]) -> dict[str, Any]:
    lines = [
        f"Oculus bug ID: {_text(bug.get('id'), 80)}",
        f"Application: {_text(bug.get('application_name'), 120)}",
        f"Severity: {_text(bug.get('severity'), 16)}",
        f"Category: {_text(bug.get('category'), 80)}",
        f"Current Oculus state: {_text(bug.get('status'), 32)}",
        f"Occurrences: {_text(bug.get('occurrence_count'), 16)}",
    ]
    return {
        "type": "doc", "version": 1,
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": line}]} for line in lines],
    }


class JiraCloudAdapter:
    """Issue adapter that keeps auth, URLs, and raw remote responses private."""

    def __init__(
        self,
        base_url: str,
        email: str,
        api_token: str,
        project_key: str,
        issue_type: str = "Bug",
        *,
        client: Any | None = None,
        timeout_s: float = 8.0,
    ) -> None:
        self.base_url = validate_jira_base_url(base_url)
        if not email.strip() or not api_token.strip() or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,19}", project_key):
            raise ValueError("Jira email, API token, and project key are required")
        if not issue_type.strip() or len(issue_type) > 80 or timeout_s <= 0:
            raise ValueError("Jira issue type or timeout is invalid")
        self._auth = (email.strip(), api_token.strip())
        self._project_key = project_key
        self._issue_type = issue_type.strip()
        self._client = client
        self._timeout_s = timeout_s

    async def _request(self, method: str, path: str, *, json: Mapping[str, Any] | None = None) -> Any:
        url = f"{self.base_url}/rest/api/3/{path.lstrip('/')}"
        try:
            if self._client is not None:
                response = await self._client.request(
                    method, url, json=json, auth=self._auth, headers={"Accept": "application/json"},
                    follow_redirects=False, timeout=self._timeout_s,
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout_s, follow_redirects=False) as client:
                    response = await client.request(
                        method, url, json=json, auth=self._auth, headers={"Accept": "application/json"},
                    )
        except httpx.TransportError:
            raise RetryableJiraError("Jira transport request failed") from None
        status = response.status_code
        if 200 <= status < 300:
            if status == 204:
                return None
            try:
                return response.json()
            except (ValueError, TypeError):
                raise PermanentJiraError("Jira returned an invalid response") from None
        retry_after = 0
        if status == 429:
            try:
                retry_after = max(0, int(response.headers.get("Retry-After", "0")))
            except (ValueError, TypeError):
                retry_after = 0
        message = f"Jira returned HTTP {status}"
        if status == 429 or status == 408 or status >= 500:
            raise RetryableJiraError(message, retry_after_seconds=retry_after)
        raise PermanentJiraError(message)

    @staticmethod
    def marker_for_bug(bug_id: str) -> str:
        marker = f"oculus-bug-{bug_id.lower()}"
        if not _LABEL.fullmatch(marker):
            raise PermanentJiraError("Oculus bug ID cannot be represented as a Jira label")
        return marker

    async def _find_issue(self, marker: str) -> dict[str, str] | None:
        # Enhanced search accepts JQL in a JSON body and avoids query-string encoding limits.
        result = await self._request("POST", "search/jql", json={
            "jql": f'project = "{self._project_key}" AND labels = "{marker}"',
            "maxResults": 2, "fields": ["summary"],
        })
        if not isinstance(result, Mapping) or not isinstance(result.get("issues"), list):
            raise RetryableJiraError("Jira issue reconciliation returned an invalid response")
        issues = result["issues"]
        if len(issues) > 1:
            raise PermanentJiraError("Multiple Jira issues share the Oculus marker")
        return self._issue_identity(issues[0]) if issues else None

    def _issue_identity(self, value: Any) -> dict[str, str]:
        if not isinstance(value, Mapping):
            raise PermanentJiraError("Jira issue response is invalid")
        issue_id = _text(value.get("id"), 64)
        issue_key = _text(value.get("key"), 64)
        if (
            not re.fullmatch(r"[1-9][0-9]{0,19}", issue_id)
            or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,19}-[1-9][0-9]*", issue_key)
        ):
            raise PermanentJiraError("Jira issue response is missing an issue identity")
        return {
            "id": issue_id,
            "key": issue_key,
            "browse_url": f"{self.base_url}/browse/{issue_key}",
        }

    async def sync_bug(
        self,
        bug: Mapping[str, Any],
        mapping: Mapping[str, Any],
        *,
        before_create: Any,
    ) -> dict[str, str]:
        bug_id = _text(bug.get("id"), 80)
        marker = self.marker_for_bug(bug_id)
        issue_key = _text(mapping.get("issue_key"), 64)
        if issue_key:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,19}-[1-9][0-9]*", issue_key):
                raise PermanentJiraError("Stored Jira issue key is invalid")
            issue_id = _text(mapping.get("issue_id"), 64)
            if not re.fullmatch(r"[1-9][0-9]{0,19}", issue_id):
                raise PermanentJiraError("Stored Jira issue ID is invalid")
            await self._request("PUT", f"issue/{issue_key}", json={"fields": self._issue_fields(bug, marker)})
            return {
                "id": issue_id, "key": issue_key,
                "browse_url": _text(mapping.get("browse_url"), 500),
            }

        found = await self._find_issue(marker)
        if found is not None:
            return found
        if bool(mapping.get("create_attempted")):
            raise RetryableJiraError("Jira create outcome remains uncertain; reconciliation will retry")

        await before_create()
        fields = self._issue_fields(bug, marker)
        fields["project"] = {"key": self._project_key}
        fields["issuetype"] = {"name": self._issue_type}
        try:
            result = await self._request("POST", "issue", json={"fields": fields})
        except (RetryableJiraError, PermanentJiraError) as exc:
            if isinstance(exc, RetryableJiraError) or "invalid response" in exc.safe_message:
                raise AmbiguousJiraCreateError(
                    "Jira issue creation outcome is uncertain",
                    retry_after_seconds=exc.retry_after_seconds,
                ) from None
            raise
        try:
            return self._issue_identity(result)
        except PermanentJiraError:
            raise AmbiguousJiraCreateError("Jira issue creation outcome is uncertain") from None

    @staticmethod
    def _issue_fields(bug: Mapping[str, Any], marker: str) -> dict[str, Any]:
        title = _text(bug.get("title"), 240) or "Oculus detected an issue"
        status = re.sub(r"[^a-z0-9_-]", "-", _text(bug.get("status"), 32).lower())[:30] or "unknown"
        labels = ["oculus", marker, f"oculus-status-{status}"]
        return {
            "summary": f"[Oculus] {title}"[:255],
            "description": _description(bug),
            "labels": labels,
        }


def build_jira_delivery(adapter: JiraCloudAdapter, store: Any, project_key: str):
    """Bind the HTTP adapter to durable latest-state reads and mapping writes."""
    async def deliver(payload: Mapping[str, Any]) -> None:
        application_id = _text(payload.get("application_id"), 80)
        bug_id = _text(payload.get("bug_id"), 80)
        if not application_id or not bug_id:
            raise PermanentJiraError("Jira sync payload is invalid")
        bug = await asyncio.to_thread(store.get_bug_for_jira, application_id, bug_id)
        if bug is None:
            raise PermanentJiraError("Oculus bug no longer exists")
        mapping = await asyncio.to_thread(
            store.reserve_jira_mapping, application_id, bug_id, project_key,
        )

        async def mark_create_attempted() -> None:
            await asyncio.to_thread(store.mark_jira_create_attempted, application_id, bug_id)

        try:
            issue = await adapter.sync_bug(bug, mapping, before_create=mark_create_attempted)
            await asyncio.to_thread(store.save_jira_issue_mapping, application_id, bug_id, issue)
        except JiraDeliveryError as exc:
            await asyncio.to_thread(
                store.mark_jira_mapping_error, application_id, bug_id, exc.safe_message,
            )
            raise

    return deliver
