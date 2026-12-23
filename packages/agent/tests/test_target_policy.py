"""Deterministic tests for canonical target authorization and DNS safety."""

from __future__ import annotations

import pytest
from oculus.safety.target_policy import TargetPolicy, TargetPolicyError


class Resolver:
    def __init__(self, answers: dict[str, tuple[str, ...]]) -> None:
        self.answers = answers
        self.calls: list[str] = []

    def __call__(self, hostname: str) -> tuple[str, ...]:
        self.calls.append(hostname)
        return self.answers.get(hostname, ("93.184.216.34",))


def test_target_policy_normalizes_host_and_default_port():
    resolver = Resolver({"app.example.test": ("93.184.216.34",)})
    policy = TargetPolicy(allowed_domains=("example.test",), resolver=resolver)

    result = policy.validate_url("HTTPS://APP.EXAMPLE.TEST.:443/a?q=1")

    assert result == "https://app.example.test/a?q=1"
    assert resolver.calls == ["app.example.test"]


@pytest.mark.parametrize(
    "url",
    (
        "https://user:password@app.example.test/",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "//app.example.test/path",
        "https://app.example.test:bad/",
    ),
)
def test_target_policy_rejects_credentials_and_non_http_or_malformed_urls(url: str):
    policy = TargetPolicy(
        allowed_domains=("example.test",), resolver=Resolver({})
    )

    with pytest.raises(TargetPolicyError):
        policy.validate_url(url)


@pytest.mark.parametrize(
    "url",
    (
        "http://example.test.evil.invalid/",
        "https://evil-example.test/",
        "https://notexample.test/",
    ),
)
def test_target_policy_enforces_domain_boundaries(url: str):
    policy = TargetPolicy(
        allowed_domains=("example.test",), resolver=Resolver({})
    )

    with pytest.raises(TargetPolicyError):
        policy.validate_url(url)


def test_target_policy_rejects_private_and_mixed_dns_answers():
    for answers in (
        ("127.0.0.1",),
        ("10.20.30.40",),
        ("::1",),
        ("93.184.216.34", "192.168.1.7"),
    ):
        policy = TargetPolicy(
            allowed_domains=("example.test",),
            resolver=Resolver({"app.example.test": answers}),
        )
        with pytest.raises(TargetPolicyError):
            policy.validate_url("https://app.example.test/")


def test_target_policy_allows_private_target_only_when_explicitly_enabled():
    resolver = Resolver({"qa.internal.test": ("10.0.0.12",)})
    policy = TargetPolicy(
        allowed_domains=("internal.test",),
        allow_private_targets=True,
        resolver=resolver,
    )

    assert policy.validate_url("http://qa.internal.test:8080/") == (
        "http://qa.internal.test:8080/"
    )


@pytest.mark.parametrize("address", ("169.254.169.254", "169.254.170.2", "fd00:ec2::254", "fe80::1"))
def test_target_policy_blocks_metadata_and_link_local_even_with_private_opt_in(address: str):
    policy = TargetPolicy(
        allowed_domains=("internal.test",),
        allow_private_targets=True,
        resolver=Resolver({"metadata.internal.test": (address,)}),
    )

    with pytest.raises(TargetPolicyError, match="metadata and link-local"):
        policy.validate_url("http://metadata.internal.test/")


def test_target_policy_resolves_and_denies_private_ip_literal():
    policy = TargetPolicy(
        allowed_domains=("127.0.0.1",), resolver=Resolver({})
    )

    with pytest.raises(TargetPolicyError):
        policy.validate_url("http://127.0.0.1:3100/")


def test_target_policy_applies_base_url_scope_and_resolves_relative_redirects():
    policy = TargetPolicy(
        allowed_domains=("example.test",), resolver=Resolver({})
    )
    base = "https://app.example.test/start"

    assert policy.validate_url("/next", base_url=base) == (
        "https://app.example.test/next"
    )
    with pytest.raises(TargetPolicyError):
        policy.validate_url("https://evil.example/", base_url=base)


def test_redirect_chain_must_reauthorize_each_hop():
    policy = TargetPolicy(
        allowed_domains=("example.test",), resolver=Resolver({})
    )
    first = policy.validate_url("https://app.example.test/start")
    second = policy.validate_url("/login", base_url=first)
    assert second == "https://app.example.test/login"

    with pytest.raises(TargetPolicyError):
        policy.validate_url("http://127.0.0.1/admin", base_url=second)
