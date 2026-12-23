from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from oculus.integrations.linear import (
    AmbiguousLinearCreateError,
    LinearCloudAdapter,
    PermanentLinearError,
    RetryableLinearError,
    validate_linear_team_id,
)

TEAM_ID = "9cfb482a-81e3-4154-b5b9-2c805e70a02d"
ISSUE = {
    "id": "9cfb482a-81e3-4154-b5b9-2c805e70a02e",
    "identifier": "ARG-23",
    "url": "https://linear.app/oculus/issue/ARG-23/checkout-total-differs",
}
BUG = {
    "id": "bug-abc123", "title": "Checkout total differs", "status": "OPEN", "severity": "P1",
    "category": "functional", "occurrence_count": 2, "application_name": "Shop",
    "expected": "secret expected", "actual": "secret actual", "affected_paths": ["/checkout"],
}


def _adapter(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return LinearCloudAdapter("linear-private-token", TEAM_ID, client=client), client


def test_linear_team_id_is_validated():
    assert validate_linear_team_id(TEAM_ID) == TEAM_ID
    for invalid in ("", "team-1", "https://api.linear.app", "00000000-0000-0000-0000-000000000000"):
        with pytest.raises(ValueError):
            validate_linear_team_id(invalid)


def test_create_uses_team_and_stable_marker_without_evidence_or_raw_output():
    requests = []

    def handler(request):
        requests.append(request)
        body = request.read().decode()
        if "issueSearch" in body:
            return httpx.Response(200, json={"data": {"issueSearch": []}})
        return httpx.Response(200, json={"data": {"issueCreate": {"success": True, "issue": ISSUE}}})

    adapter, client = _adapter(handler)
    marked = []

    async def exercise():
        async def before_create():
            marked.append(True)
        issue = await adapter.sync_bug(BUG, {"create_attempted": False}, before_create=before_create)
        await client.aclose()
        return issue

    issue = asyncio.run(exercise())
    assert issue == {"id": ISSUE["id"], "key": "ARG-23", "browse_url": ISSUE["url"]}
    assert marked == [True]
    assert len(requests) == 2
    assert all(request.url == "https://api.linear.app/graphql" for request in requests)
    assert requests[0].headers["authorization"] == "linear-private-token"
    body = requests[1].read().decode()
    assert "oculus-bug-bug-abc123" in body
    assert json.loads(requests[1].content)["variables"]["input"]["priority"] == 2
    assert "secret expected" not in body and "secret actual" not in body and "/checkout" not in body


def test_update_refreshes_linear_priority_from_current_bug_severity():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": {"issueUpdate": {"success": True, "issue": ISSUE}}})

    adapter, client = _adapter(handler)
    asyncio.run(adapter.sync_bug(
        {**BUG, "severity": "P0"},
        {"issue_id": ISSUE["id"], "issue_key": ISSUE["identifier"]},
        before_create=lambda: None,
    ))
    asyncio.run(client.aclose())
    assert json.loads(requests[0].content)["variables"]["input"]["priority"] == 1


def test_ambiguous_create_reconciles_by_exact_marker_without_reposting():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": {"issueSearch": [{
            **ISSUE, "description": "Oculus bug record\n<!-- oculus-bug-bug-abc123 -->",
        }]}})

    adapter, client = _adapter(handler)
    issue = asyncio.run(adapter.sync_bug(BUG, {"create_attempted": True}, before_create=lambda: None))
    asyncio.run(client.aclose())
    assert issue["key"] == "ARG-23"
    assert len(requests) == 1


def test_missing_reconciliation_match_after_prior_create_does_not_repost():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"data": {"issueSearch": []}})

    adapter, client = _adapter(handler)
    with pytest.raises(RetryableLinearError, match="uncertain"):
        asyncio.run(adapter.sync_bug(BUG, {"create_attempted": True}, before_create=lambda: None))
    asyncio.run(client.aclose())
    assert len(calls) == 1


def test_ambiguous_create_never_leaks_api_key_and_preserves_rate_limit():
    def handler(request):
        if "issueSearch" in request.read().decode():
            return httpx.Response(200, json={"data": {"issueSearch": []}})
        return httpx.Response(429, headers={"Retry-After": "19"}, text="linear-private-token")

    adapter, client = _adapter(handler)
    with pytest.raises(AmbiguousLinearCreateError) as caught:
        asyncio.run(adapter.sync_bug(BUG, {"create_attempted": False}, before_create=lambda: None))
    asyncio.run(client.aclose())
    assert caught.value.retry_after_seconds == 19
    assert "linear-private-token" not in str(caught.value)


@pytest.mark.parametrize(("status", "error_type"), [(429, RetryableLinearError), (503, RetryableLinearError), (401, PermanentLinearError)])
def test_http_errors_are_classified_without_response_body(status, error_type):
    def handler(request):
        return httpx.Response(status, headers={"Retry-After": "5"}, text="linear-private-token")

    adapter, client = _adapter(handler)
    with pytest.raises(error_type) as caught:
        asyncio.run(adapter._graphql("query { viewer { id } }", {}))
    asyncio.run(client.aclose())
    assert "linear-private-token" not in str(caught.value)
    if status == 429:
        assert caught.value.retry_after_seconds == 5


def test_graphql_errors_are_not_treated_as_success():
    def handler(request):
        return httpx.Response(200, json={"data": {"issueCreate": None}, "errors": [{"message": "private details"}]})

    adapter, client = _adapter(handler)
    with pytest.raises(PermanentLinearError) as caught:
        asyncio.run(adapter._graphql("mutation { issueCreate(input: {}) { success } }", {}))
    asyncio.run(client.aclose())
    assert "private details" not in str(caught.value)


def test_bad_external_identity_is_rejected():
    with pytest.raises(PermanentLinearError):
        LinearCloudAdapter._identity({**ISSUE, "url": "https://attacker.example/issue/ARG-23"})


def test_linear_identity_accepts_legacy_issue_urls():
    legacy = LinearCloudAdapter._identity({
        **ISSUE, "url": "https://linear.app/issue/ARG-23/checkout-total-differs",
    })
    assert legacy["browse_url"] == "https://linear.app/issue/ARG-23/checkout-total-differs"
