"""Minimal, isolated delivery adapter for Slack incoming webhooks."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx


class SlackDeliveryError(RuntimeError):
    """Base class for Slack delivery failures."""

    permanent = False
    retry_after_seconds = 0

    def __init__(self, safe_message: str, *, permanent: bool = False, retry_after_seconds: int = 0) -> None:
        super().__init__(safe_message)
        self.safe_message = safe_message
        self.permanent = permanent
        self.retry_after_seconds = max(0, retry_after_seconds)


class RetryableSlackError(SlackDeliveryError):
    """A delivery failure that may succeed when retried."""


class PermanentSlackError(SlackDeliveryError):
    """A delivery failure that should not be retried unchanged."""

    def __init__(self, safe_message: str) -> None:
        super().__init__(safe_message, permanent=True)


_ALLOWED_FIELDS: tuple[tuple[str, str], ...] = (
    ("title", "Title"),
    ("summary", "Summary"),
    ("severity", "Severity"),
    ("application", "Application"),
    ("bug_id", "Bug ID"),
    ("url", "URL"),
)
_FIELD_LIMIT = 500
_MESSAGE_LIMIT = 3000
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def _validate_webhook_url(webhook_url: str) -> None:
    """Reject destinations other than Slack's HTTPS incoming webhook endpoint."""
    if not isinstance(webhook_url, str):
        raise TypeError("Slack webhook URL must be an HTTPS Slack webhook URL")
    try:
        parsed = urlsplit(webhook_url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Slack webhook URL must be an HTTPS Slack webhook URL") from exc

    path_parts = parsed.path.split("/")
    valid_path = (
        len(path_parts) >= 4
        and path_parts[0] == ""
        and path_parts[1] == "services"
        and all(path_parts[2:])
    )
    if (
        parsed.scheme != "https"
        or parsed.hostname != "hooks.slack.com"
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or not valid_path
        or any(char.isspace() for char in webhook_url)
    ):
        raise ValueError("Slack webhook URL must be an HTTPS Slack webhook URL")


def _clean_value(value: Any) -> str:
    """Return a bounded, single-line value safe for a plain-text Slack message."""
    if value is None or isinstance(value, (Mapping, list, tuple, set)):
        return ""
    text = _CONTROL_CHARS.sub(" ", str(value))
    text = " ".join(text.split())
    # Plain text mode already disables Slack markdown. Neutralize mention/link
    # delimiters as defense in depth against notifications and link markup.
    text = text.replace("@", "＠").replace("<", "‹").replace(">", "›")
    return text[:_FIELD_LIMIT]


def build_slack_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    """Build a bounded plain-text payload from the supported bug event fields."""
    if not isinstance(event, Mapping):
        raise TypeError("Bug event must be a mapping")

    lines = ["Oculus detected a bug"]
    for key, label in _ALLOWED_FIELDS:
        value = _clean_value(event.get(key))
        if value:
            lines.append(f"{label}: {value}")
    text = "\n".join(lines)[:_MESSAGE_LIMIT]
    return {"text": text, "mrkdwn": False}


class SlackWebhookAdapter:
    """Deliver bug events to a configured Slack incoming webhook.

    The webhook URL is kept private and is never included in errors or logs.
    A caller may inject an async HTTP client for reuse or testing; otherwise a
    short-lived client is created for each delivery.
    """

    def __init__(
        self,
        webhook_url: str,
        *,
        client: Any | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        _validate_webhook_url(webhook_url)
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self._webhook_url = webhook_url
        self._client = client
        self._timeout_s = timeout_s

    async def deliver(self, event: Mapping[str, Any]) -> None:
        """Post one bug event, raising a retryable or permanent safe error."""
        payload = build_slack_payload(event)
        try:
            if self._client is not None:
                response = await self._client.post(
                    self._webhook_url,
                    json=payload,
                    follow_redirects=False,
                    timeout=self._timeout_s,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=self._timeout_s,
                    follow_redirects=False,
                ) as client:
                    response = await client.post(self._webhook_url, json=payload)
        except httpx.TransportError:
            # Do not chain the transport exception: it may contain request URL,
            # including the webhook secret, in its formatted representation.
            raise RetryableSlackError("Slack webhook transport failed") from None

        status = response.status_code
        if 200 <= status < 300:
            return
        if status == 429 or 500 <= status < 600:
            retry_after = 0
            if status == 429:
                try:
                    retry_after = max(0, int(getattr(response, "headers", {}).get("Retry-After", "0")))
                except (TypeError, ValueError):
                    retry_after = 0
            raise RetryableSlackError(
                f"Slack webhook returned retryable HTTP {status}", retry_after_seconds=retry_after,
            )
        raise PermanentSlackError(f"Slack webhook returned permanent HTTP {status}")
