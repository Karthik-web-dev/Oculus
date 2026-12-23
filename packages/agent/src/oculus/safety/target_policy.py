"""Canonical target URL authorization and DNS-based network boundary checks."""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urljoin, urlsplit, urlunsplit


class TargetPolicyError(ValueError):
    """A target URL violates Oculus's URL or network authorization policy."""


Resolver = Callable[[str], Iterable[str]]
_NUMERIC_HOST = re.compile(r"^[0-9.]+$")
_BLOCKED_METADATA_IPS = frozenset({
    ipaddress.ip_address("169.254.169.254"),  # Common cloud metadata endpoint.
    ipaddress.ip_address("169.254.170.2"),  # ECS task credentials endpoint.
    ipaddress.ip_address("fd00:ec2::254"),  # AWS IPv6 metadata endpoint.
})


def _system_resolver(hostname: str) -> tuple[str, ...]:
    try:
        records = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise TargetPolicyError(f"Target hostname could not be resolved: {hostname}") from exc
    return tuple(dict.fromkeys(record[4][0] for record in records))


class TargetPolicy:
    """Validate target URLs against host allowlists and every resolved IP address.

    ``allow_private_targets`` is an explicit operator opt-in for testing services on
    private networks. Cloud metadata's link-local address remains blocked unconditionally.
    """

    def __init__(
        self,
        *,
        allowed_domains: Iterable[str] = (),
        allow_private_targets: bool = False,
        resolver: Resolver | None = None,
    ) -> None:
        self.allowed_domains = frozenset(
            self._normalize_host(domain) for domain in allowed_domains if domain.strip()
        )
        self.allow_private_targets = allow_private_targets
        self.resolver = resolver or _system_resolver

    @staticmethod
    def _normalize_host(hostname: str) -> str:
        value = hostname.strip().rstrip(".").lower()
        try:
            return value.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise TargetPolicyError("Target hostname is malformed") from exc

    def _host_allowed(self, hostname: str) -> bool:
        if not self.allowed_domains:
            return True
        return any(
            hostname == domain or hostname.endswith("." + domain)
            for domain in self.allowed_domains
        )

    def validate_url(self, url: str, *, base_url: str | None = None) -> str:
        """Return a normalized absolute URL or raise :class:`TargetPolicyError`.

        Call this separately for each redirect destination. Relative locations are
        resolved against the previous hop and undergo the same hostname/DNS checks.
        """
        if not isinstance(url, str) or not url.strip():
            raise TargetPolicyError("Target URL is required")
        value = url.strip()
        if base_url is not None:
            value = urljoin(base_url, value)
        try:
            parts = urlsplit(value)
            port = parts.port
            hostname = parts.hostname
        except ValueError as exc:
            raise TargetPolicyError("Target URL is malformed") from exc
        scheme = parts.scheme.lower()
        if scheme not in {"http", "https"} or not parts.netloc or not hostname:
            raise TargetPolicyError("Only absolute HTTP(S) target URLs are supported")
        if parts.username is not None or parts.password is not None:
            raise TargetPolicyError("Target URLs must not contain credentials")
        if any(ord(char) < 32 for char in value):
            raise TargetPolicyError("Target URL contains control characters")

        host = self._normalize_host(hostname)
        if _NUMERIC_HOST.fullmatch(host) and not self._is_ip(host):
            # Chromium accepts legacy integer/octal/hex IPv4 forms. They must not
            # evade address checks by being sent through a resolver as DNS names.
            raise TargetPolicyError("Non-canonical numeric IP targets are not allowed")
        if not self._host_allowed(host):
            raise TargetPolicyError("Target host is outside OCULUS_ALLOWED_DOMAINS")

        addresses: tuple[str, ...]
        if self._is_ip(host):
            addresses = (host,)
        else:
            try:
                addresses = tuple(dict.fromkeys(self.resolver(host)))
            except TargetPolicyError:
                raise
            except Exception as exc:
                raise TargetPolicyError(f"Target hostname could not be resolved: {host}") from exc
        if not addresses:
            raise TargetPolicyError(f"Target hostname has no addresses: {host}")
        for address in addresses:
            try:
                parsed_ip = ipaddress.ip_address(address)
            except ValueError as exc:
                raise TargetPolicyError("Target DNS returned an invalid address") from exc
            if parsed_ip in _BLOCKED_METADATA_IPS or parsed_ip.is_link_local:
                raise TargetPolicyError("Cloud metadata and link-local targets are not permitted")
            loopback_opt_in = parsed_ip.is_loopback and self.allow_private_targets
            if parsed_ip.is_unspecified or parsed_ip.is_multicast:
                raise TargetPolicyError("Target resolves to a prohibited IP address")
            if parsed_ip.is_reserved and not loopback_opt_in:
                raise TargetPolicyError("Target resolves to a prohibited IP address")
            if not parsed_ip.is_global and not self.allow_private_targets:
                raise TargetPolicyError("Target resolves to a private or local IP address")

        netloc_host = f"[{host}]" if ":" in host else host
        default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
        netloc = netloc_host if port is None or default_port else f"{netloc_host}:{port}"
        path = parts.path or "/"
        return urlunsplit((scheme, netloc, path, parts.query, ""))

    @staticmethod
    def _is_ip(hostname: str) -> bool:
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            return False
        return True
