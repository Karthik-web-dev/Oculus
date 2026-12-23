from __future__ import annotations

import asyncio

import httpx
import pytest
from oculus.integrations.jira import (
    AmbiguousJiraCreateError,
    JiraCloudAdapter,
    PermanentJiraError,
    RetryableJiraError,
    validate_jira_base_url,
)


def _adapter(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return JiraCloudAdapter(
        "https://oculus-demo.atlassian.net", "bot@example.test", "private-token", "OCULUS",
        client=client,
    ), client


BUG = {
    "id": "bug-abc123", "title": "Checkout total differs", "status": "OPEN", "severity": "P1",
    "category": "functional", "occurrence_count": 2, "application_name": "Shop",
    "affected_paths": ["/checkout"], "expected": "secret expected", "actual": "secret actual",
}


def test_jira_url_is_limited_to_https_atlassian_cloud_origin():
    assert validate_jira_base_url("https://oculus-demo.atlassian.net/") == "https://oculus-demo.atlassian.net"
    for value in (
        "http://oculus-demo.atlassian.net", "https://attacker.example", "https://a.atlassian.net.evil.test",
        "https://user:password@oculus-demo.atlassian.net", "https://oculus-demo.atlassian.net/path",
    ):
        with pytest.raises(ValueError):
            validate_jira_base_url(value)


def test_create_uses_adf_and_stable_marker_without_evidence_or_raw_output():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/search/jql"):
            return httpx.Response(200, json={"issues": []})
        return httpx.Response(201, json={"id": "10023", "key": "OCULUS-23"})

    adapter, client = _adapter(handler)

    async def exercise():
        marked = []
        async def mark():
            marked.append(True)
        issue = await adapter.sync_bug(BUG, {"create_attempted": False}, before_create=mark)
        await client.aclose()
        return issue, marked

    issue, marked = asyncio.run(exercise())
    assert issue == {"id": "10023", "key": "OCULUS-23", "browse_url": "https://oculus-demo.atlassian.net/browse/OCULUS-23"}
    assert marked == [True]
    assert [request.method for request in requests] == ["POST", "POST"]
    body = requests[1].read().decode()
    assert "oculus-bug-bug-abc123" in body and '"type":"doc"' in body
    assert "secret expected" not in body and "secret actual" not in body and "/checkout" not in body
    assert requests[1].url.path.endswith("/issue")


def test_ambiguous_create_is_reconciled_without_second_create():
    methods = []

    def handler(request):
        methods.append(request.method)
        if request.url.path.endswith("/search/jql"):
            return httpx.Response(200, json={"issues": [{"id": "10023", "key": "OCULUS-23"}]})
        raise AssertionError("a create must not be repeated after an ambiguous result")

    adapter, client = _adapter(handler)
    issue = asyncio.run(adapter.sync_bug(BUG, {"create_attempted": True}, before_create=lambda: None))
    asyncio.run(client.aclose())
    assert issue["key"] == "OCULUS-23"
    assert methods == ["POST"]


def test_missing_reconciliation_result_after_create_attempt_never_reposts():
    methods = []

    def handler(request):
        methods.append(request.method)
        return httpx.Response(200, json={"issues": []})

    adapter, client = _adapter(handler)
    with pytest.raises(RetryableJiraError, match="uncertain"):
        async def no_create():
            return None
        asyncio.run(adapter.sync_bug(BUG, {"create_attempted": True}, before_create=no_create))
    asyncio.run(client.aclose())
    assert methods == ["POST"]


def test_create_transport_error_is_ambiguous_and_redacts_credentials():
    def handler(request):
        if request.url.path.endswith("/search/jql"):
            return httpx.Response(200, json={"issues": []})
        raise httpx.ConnectError("failed", request=request)

    adapter, client = _adapter(handler)
    with pytest.raises(AmbiguousJiraCreateError) as caught:
        async def mark():
            return None
        asyncio.run(adapter.sync_bug(BUG, {"create_attempted": False}, before_create=mark))
    asyncio.run(client.aclose())
    assert "private-token" not in str(caught.value)
    assert "atlassian.net" not in str(caught.value)


def test_create_429_preserves_retry_after_while_requiring_reconciliation():
    def handler(request):
        if request.url.path.endswith("/search/jql"):
            return httpx.Response(200, json={"issues": []})
        return httpx.Response(429, headers={"Retry-After": "17"}, text="private-token")

    adapter, client = _adapter(handler)

    async def mark():
        return None

    with pytest.raises(AmbiguousJiraCreateError) as caught:
        asyncio.run(adapter.sync_bug(BUG, {"create_attempted": False}, before_create=mark))
    asyncio.run(client.aclose())
    assert caught.value.retry_after_seconds == 17
    assert "private-token" not in str(caught.value)


@pytest.mark.parametrize(("status", "error_type"), [(429, RetryableJiraError), (503, RetryableJiraError), (400, PermanentJiraError)])
def test_jira_error_classification_is_safe(status, error_type):
    def handler(request):
        return httpx.Response(status, headers={"Retry-After": "17"}, text="token=private-token")

    adapter, client = _adapter(handler)
    with pytest.raises(error_type) as caught:
        asyncio.run(adapter._request("PUT", "issue/OCULUS-23", json={"fields": {}}))
    asyncio.run(client.aclose())
    assert "private-token" not in str(caught.value)
    if status == 429:
        assert caught.value.retry_after_seconds == 17


def test_update_uses_fields_endpoint_without_workflow_transition():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(204)

    adapter, client = _adapter(handler)
    async def no_create():
        return None
    issue = asyncio.run(adapter.sync_bug(
        BUG, {"issue_id": "10023", "issue_key": "OCULUS-23", "browse_url": "https://oculus-demo.atlassian.net/browse/OCULUS-23"},
        before_create=no_create,
    ))
    asyncio.run(client.aclose())
    assert issue["key"] == "OCULUS-23"
    assert requests[0].method == "PUT"
    assert requests[0].url.path.endswith("/issue/OCULUS-23")
    assert "/transitions" not in requests[0].url.path


def test_update_rejects_corrupt_issue_key_before_making_a_request():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(204)

    adapter, client = _adapter(handler)
    with pytest.raises(PermanentJiraError, match="issue key"):
        asyncio.run(adapter.sync_bug(
            BUG, {"issue_id": "10023", "issue_key": "OCULUS-23/../../search", "browse_url": ""},
            before_create=lambda: None,
        ))
    asyncio.run(client.aclose())
    assert requests == []
