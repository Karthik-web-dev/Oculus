from __future__ import annotations

import asyncio
import ipaddress
import socket

import pytest
from oculus.browser import egress_proxy as proxy


@pytest.mark.parametrize("value", ["8.8.8.8", "2606:4700:4700::1111"])
def test_public_address_is_accepted(value: str) -> None:
    assert proxy._validate_addresses("example.com", 443, [value]) == [ipaddress.ip_address(value)]


@pytest.mark.parametrize(
    "value",
    ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.2", "169.254.1.1", "169.254.169.254", "100.100.100.200", "224.0.0.1", "0.0.0.0", "240.0.0.1", "::1", "fc00::1", "fe80::1", "ff02::1", "fd00:ec2::254"],
)
def test_non_public_addresses_are_rejected(value: str) -> None:
    with pytest.raises(proxy.ProxyError):
        proxy._validate_addresses("evil.example", 443, [value])


def test_mixed_public_and_private_dns_answers_are_rejected() -> None:
    with pytest.raises(proxy.ProxyError):
        proxy._validate_addresses("example.com", 443, ["8.8.8.8", "10.0.0.2"])


@pytest.mark.parametrize("host,port", [("sample-app", 3100), ("temporal-rig", 3200)])
def test_exact_demo_host_and_port_permit_private_addresses(host: str, port: int) -> None:
    assert proxy._validate_addresses(host, port, ["172.20.0.3"]) == [ipaddress.ip_address("172.20.0.3")]


@pytest.mark.parametrize("host,port", [("sample-app", 3200), ("temporal-rig", 3100), ("sample-app.evil", 3100), ("localhost", 3100)])
def test_demo_private_allowlist_requires_exact_host_and_port(host: str, port: int) -> None:
    with pytest.raises(proxy.ProxyError):
        proxy._validate_addresses(host, port, ["172.20.0.3"])


def test_demo_allowlist_still_rejects_loopback_and_metadata() -> None:
    for address in ("127.0.0.1", "169.254.169.254", "100.100.100.200", "fd00:ec2::254"):
        with pytest.raises(proxy.ProxyError):
            proxy._validate_addresses("sample-app", 3100, [address])


@pytest.mark.parametrize("authority", ["", "user@host:443", "host:0", "host:65536", "host:abc", "2001:4860:4860::8888:443", "[not-ip]:443", "[::1]x:443", "host%2f:443"])
def test_malformed_authorities_are_rejected(authority: str) -> None:
    with pytest.raises(proxy.ProxyError):
        proxy._parse_authority(authority)


@pytest.mark.parametrize("target", ["https://example.com/", "http://u:p@example.com/", "http://example.com:8080/", "http://sample-app:3200/"])
def test_http_target_scheme_userinfo_and_ports_are_rejected(target: str) -> None:
    async def exercise() -> bytes:
        client_reader, client_writer = await asyncio.open_connection("127.0.0.1", port)
        client_writer.write(f"GET {target} HTTP/1.1\r\nHost: ignored\r\n\r\n".encode())
        await client_writer.drain()
        response = await asyncio.wait_for(client_reader.read(), 2)
        client_writer.close()
        await client_writer.wait_closed()
        return response

    async def run() -> bytes:
        server = await asyncio.start_server(proxy.handle_client, "127.0.0.1", 0, limit=proxy._HEADER_LIMIT)
        nonlocal port
        port = server.sockets[0].getsockname()[1]
        async with server:
            return await exercise()

    port = 0
    response = asyncio.run(run())
    assert response.startswith(b"HTTP/1.1 400")


@pytest.mark.parametrize(
    "value,family",
    [("8.8.8.8", socket.AF_INET), ("2606:4700:4700::1111", socket.AF_INET6)],
)
def test_pinned_socket_uses_numeric_ip_without_second_dns_lookup(
    monkeypatch: pytest.MonkeyPatch, value: str, family: int
) -> None:
    seen: list[tuple[str, int, int]] = []

    async def fake_open_connection(host: str, port: int, *, family: int):
        seen.append((host, port, family))
        return object(), object()

    monkeypatch.setattr(proxy.asyncio, "open_connection", fake_open_connection)
    asyncio.run(proxy._connect_pinned([ipaddress.ip_address(value)], 443))
    assert seen == [(value, 443, family)]


def test_connect_establishes_pinned_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> bytes:
        async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                writer.write(await asyncio.wait_for(reader.readexactly(5), 2))
                await writer.drain()
            finally:
                writer.close()

        upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
        upstream_port = upstream.sockets[0].getsockname()[1]
        monkeypatch.setattr(proxy, "_resolve", lambda host, port: asyncio.sleep(0, result=[ipaddress.ip_address("8.8.8.8")]))
        seen: list[tuple[str, int]] = []

        async def pinned(addresses, port):
            seen.append((str(addresses[0]), port))
            return await asyncio.open_connection("127.0.0.1", upstream_port)

        monkeypatch.setattr(proxy, "_connect_pinned", pinned)
        frontend = await asyncio.start_server(proxy.handle_client, "127.0.0.1", 0, limit=proxy._HEADER_LIMIT)
        frontend_port = frontend.sockets[0].getsockname()[1]
        async with frontend, upstream:
            reader, writer = await asyncio.open_connection("127.0.0.1", frontend_port)
            writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
            await writer.drain()
            response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
            writer.write(b"hello")
            await writer.drain()
            echoed = await asyncio.wait_for(reader.readexactly(5), 2)
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionResetError:
                pass
            frontend.close()
            upstream.close()
            await frontend.wait_closed()
            await upstream.wait_closed()
        assert seen == [("8.8.8.8", 443)]
        return response + echoed

    response = asyncio.run(run())
    assert response == b"HTTP/1.1 200 Connection Established\r\n\r\nhello"


def test_disallowed_client_is_rejected_before_request_read_or_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> bytes:
        async def unexpected_resolve(host: str, port: int):
            raise AssertionError("unauthorized client must be rejected before DNS")

        monkeypatch.setattr(proxy, "_resolve", unexpected_resolve)
        permitted = proxy._normalize_clients(["192.0.2.50"])
        server = await asyncio.start_server(
            lambda reader, writer: proxy.handle_client(reader, writer, permitted),
            "127.0.0.1",
            0,
            limit=proxy._HEADER_LIMIT,
        )
        server_port = server.sockets[0].getsockname()[1]
        async with server:
            reader, writer = await asyncio.open_connection("127.0.0.1", server_port)
            writer.write(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
            await writer.drain()
            try:
                response = await asyncio.wait_for(reader.read(), 2)
            except ConnectionResetError:
                response = b""
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionResetError:
                pass
            server.close()
            await server.wait_closed()
        return response

    assert asyncio.run(run()) == b""


def test_empty_proxy_source_allowlist_fails_closed() -> None:
    with pytest.raises(ValueError, match="at least one allowed"):
        proxy._normalize_clients([])
