from __future__ import annotations

import httpx
import pytest
from oculus.integrations.slack import (
    PermanentSlackError,
    RetryableSlackError,
    SlackWebhookAdapter,
    build_slack_payload,
)

WEBHOOK = "https://hooks.slack.com/services/T00000000/B00000000/secret-token"


class FakeResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class FakeClient:
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[tuple[str, dict[str, object], bool, float]] = []

    async def post(self, url: str, *, json: dict[str, object], follow_redirects: bool, timeout: float):
        self.calls.append((url, json, follow_redirects, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_rejects_non_slack_and_unsafe_webhook_urls_without_exposing_secret() -> None:
    secret = "sensitive-token"
    candidates = (
        f"https://evil.example/services/{secret}",
        f"http://hooks.slack.com/services/{secret}",
        f"https://hooks.slack.com.evil.example/services/{secret}",
        f"https://user:{secret}@hooks.slack.com/services/T/B/{secret}",
        f"https://hooks.slack.com:8443/services/T/B/{secret}",
        f"https://hooks.slack.com/services/T/B/{secret}?x=1",
        f"https://hooks.slack.com/services/T/B/{secret}#fragment",
        "https://hooks.slack.com/other/path",
    )
    for candidate in candidates:
        with pytest.raises(ValueError) as error:
            SlackWebhookAdapter(candidate)
        assert secret not in str(error.value)


def test_payload_is_plain_text_bounded_and_sanitizes_untrusted_content() -> None:
    payload = build_slack_payload(
        {
            "title": "@here <https://evil.example|click>\nInjected line\x00",
            "summary": "x" * 1000,
            "severity": "high",
            "unapproved_field": "must not appear",
        }
    )

    assert payload["mrkdwn"] is False
    assert "＠here ‹https://evil.example|click› Injected line" in payload["text"]
    assert len(payload["text"]) <= 3000
    assert len(payload["text"].split("Summary: ")[1].splitlines()[0]) == 500
    assert "must not appear" not in payload["text"]


@pytest.mark.asyncio
async def test_delivers_payload_without_returning_webhook_secret() -> None:
    client = FakeClient(FakeResponse(200))
    adapter = SlackWebhookAdapter(WEBHOOK, client=client, timeout_s=2.5)

    result = await adapter.deliver({"title": "Checkout failed", "bug_id": "BUG-17"})

    assert result is None
    assert len(client.calls) == 1
    url, payload, follow_redirects, timeout = client.calls[0]
    assert url == WEBHOOK
    assert follow_redirects is False
    assert timeout == 2.5
    assert payload == {
        "text": "Oculus detected a bug\nTitle: Checkout failed\nBug ID: BUG-17",
        "mrkdwn": False,
    }
    assert "secret-token" not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_rate_limit_and_server_errors_are_retryable(status: int) -> None:
    adapter = SlackWebhookAdapter(WEBHOOK, client=FakeClient(FakeResponse(status)))

    with pytest.raises(RetryableSlackError, match=f"HTTP {status}") as error:
        await adapter.deliver({"title": "Bug"})

    assert "secret-token" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [300, 400, 401, 403, 404])
async def test_other_non_success_statuses_are_permanent(status: int) -> None:
    adapter = SlackWebhookAdapter(WEBHOOK, client=FakeClient(FakeResponse(status)))

    with pytest.raises(PermanentSlackError, match=f"HTTP {status}") as error:
        await adapter.deliver({"title": "Bug"})

    assert "secret-token" not in str(error.value)


@pytest.mark.asyncio
async def test_transport_timeout_is_retryable_and_error_does_not_leak_secret() -> None:
    adapter = SlackWebhookAdapter(
        WEBHOOK,
        client=FakeClient(httpx.ReadTimeout(f"request to {WEBHOOK} timed out")),
    )

    with pytest.raises(RetryableSlackError) as error:
        await adapter.deliver({"title": "Bug"})

    assert str(error.value) == "Slack webhook transport failed"
    assert "secret-token" not in str(error.value)
    assert "secret-token" not in repr(error.value.__cause__)
