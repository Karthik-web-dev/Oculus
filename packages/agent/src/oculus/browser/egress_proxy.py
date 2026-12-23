"""Small, fail-closed HTTP CONNECT proxy for browser egress.

This module is intended to run as a dedicated sidecar. It resolves destination
names itself, validates every DNS answer, and opens sockets to numeric addresses
so the validated lookup cannot be replaced by a second resolver lookup.
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import re
import socket
from collections.abc import Iterable
from urllib.parse import urlsplit

_LOG = logging.getLogger("oculus.browser.egress_proxy")
_HEADER_LIMIT = 16 * 1024
_BODY_LIMIT = 16 * 1024 * 1024
_IDLE_TIMEOUT = 30.0
_CONNECT_TIMEOUT = 10.0
_TUNNEL_LIMIT = 300.0
_DEMO_TARGETS = {("sample-app", 3100), ("temporal-rig", 3200)}
_METADATA_V4 = tuple(ipaddress.ip_network(value) for value in ("169.254.169.254/32", "100.100.100.200/32"))
_METADATA_V6 = tuple(ipaddress.ip_network(value) for value in ("fd00:ec2::254/128",))
_TOKEN = re.compile(rb"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


class ProxyError(ValueError):
    """A request rejected by the proxy policy or HTTP parser."""


def _blocked_special(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv4Address):
        return any(address in network for network in _METADATA_V4)
    return any(address in network for network in _METADATA_V6)


def _normalize_clients(values: Iterable[str]) -> frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    clients: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for value in values:
        address = ipaddress.ip_address(value)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        clients.add(address)
    if not clients:
        raise ValueError("at least one allowed proxy client IP is required")
    return frozenset(clients)


def _peer_is_allowed(
    peername: object,
    allowed_clients: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address],
) -> bool:
    if not isinstance(peername, tuple) or not peername or not isinstance(peername[0], str):
        return False
    try:
        address = ipaddress.ip_address(peername[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address in allowed_clients


def _parse_authority(authority: str, default_port: int | None = None) -> tuple[str, int]:
    """Parse host[:port], requiring brackets around IPv6 literals."""
    if not authority or any(ord(ch) <= 32 or ord(ch) == 127 for ch in authority):
        raise ProxyError("invalid authority")
    if "@" in authority or "%" in authority or "\\" in authority:
        raise ProxyError("userinfo or escaped authority is forbidden")
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise ProxyError("malformed IPv6 authority")
        host = authority[1:end]
        suffix = authority[end + 1 :]
        try:
            parsed = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ProxyError("invalid IPv6 literal") from exc
        if not isinstance(parsed, ipaddress.IPv6Address):
            raise ProxyError("brackets require IPv6")
        if suffix:
            if not suffix.startswith(":") or not suffix[1:].isdigit():
                raise ProxyError("invalid port")
            port = int(suffix[1:])
        elif default_port is not None:
            port = default_port
        else:
            raise ProxyError("port required")
        normalized = parsed.compressed
    else:
        if authority.count(":") > 1:
            raise ProxyError("IPv6 literals must be bracketed")
        if ":" in authority:
            host, raw_port = authority.rsplit(":", 1)
            if not raw_port.isdigit():
                raise ProxyError("invalid port")
            port = int(raw_port)
        elif default_port is not None:
            host, port = authority, default_port
        else:
            raise ProxyError("port required")
        if not host or len(host) > 253:
            raise ProxyError("invalid host")
        try:
            parsed = ipaddress.ip_address(host)
        except ValueError:
            try:
                normalized = host.rstrip(".").encode("idna").decode("ascii").lower()
            except UnicodeError as exc:
                raise ProxyError("invalid host") from exc
            if not normalized or any(not label or len(label) > 63 for label in normalized.split(".")):
                raise ProxyError("invalid host")
            if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in normalized.split(".")):
                raise ProxyError("invalid host")
        else:
            normalized = parsed.compressed
    if not 1 <= port <= 65535:
        raise ProxyError("invalid port")
    return normalized, port


def _validate_addresses(host: str, port: int, addresses: Iterable[str]) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Validate every DNS result before any connection is attempted."""
    demo = (host, port) in _DEMO_TARGETS
    parsed: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for raw in addresses:
        address = ipaddress.ip_address(raw.split("%", 1)[0])
        if _blocked_special(address) or address.is_loopback or address.is_link_local or address.is_multicast or address.is_reserved or address.is_unspecified:
            raise ProxyError("destination address is prohibited")
        if demo:
            if not address.is_private and not address.is_global:
                raise ProxyError("demo destination address is prohibited")
        elif not address.is_global:
            raise ProxyError("destination must resolve only to public addresses")
        if address not in parsed:
            parsed.append(address)
    if not parsed:
        raise ProxyError("destination did not resolve")
    return parsed


async def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    loop = asyncio.get_running_loop()
    try:
        records = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=__import__("socket").SOCK_STREAM),
            timeout=_CONNECT_TIMEOUT,
        )
    except (OSError, TimeoutError) as exc:
        raise ProxyError("destination resolution failed") from exc
    return _validate_addresses(host, port, (record[4][0] for record in records))


async def _connect_pinned(addresses: Iterable[ipaddress.IPv4Address | ipaddress.IPv6Address], port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    errors: list[OSError] = []
    for address in addresses:
        try:
            family = socket.AF_INET if address.version == 4 else socket.AF_INET6
            return await asyncio.wait_for(asyncio.open_connection(str(address), port, family=family), timeout=_CONNECT_TIMEOUT)
        except (OSError, TimeoutError) as exc:
            if isinstance(exc, OSError):
                errors.append(exc)
    raise ProxyError("destination connection failed") from (errors[-1] if errors else None)


async def _read_headers(reader: asyncio.StreamReader) -> bytes:
    try:
        return await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=_IDLE_TIMEOUT)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError) as exc:
        raise ProxyError("incomplete or oversized headers") from exc


def _parse_headers(raw: bytes) -> tuple[bytes, list[tuple[bytes, bytes]]]:
    if len(raw) > _HEADER_LIMIT or not raw.endswith(b"\r\n\r\n"):
        raise ProxyError("oversized or malformed headers")
    lines = raw[:-4].split(b"\r\n")
    if not lines or any(b"\x00" in line for line in lines):
        raise ProxyError("malformed headers")
    request_line = lines[0]
    headers: list[tuple[bytes, bytes]] = []
    for line in lines[1:]:
        if not line or line[:1] in b" \t" or b":" not in line:
            raise ProxyError("malformed header")
        name, value = line.split(b":", 1)
        if not _TOKEN.fullmatch(name) or b"\r" in value or b"\n" in value:
            raise ProxyError("malformed header")
        name = name.lower()
        value = value.strip()
        if name in (b"proxy-authorization", b"proxy-authenticate"):
            raise ProxyError("proxy authentication is unsupported")
        headers.append((name, value))
    return request_line, headers


async def _copy_exact(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, size: int) -> None:
    remaining = size
    while remaining:
        chunk = await asyncio.wait_for(reader.read(min(64 * 1024, remaining)), timeout=_IDLE_TIMEOUT)
        if not chunk:
            raise ProxyError("request body ended early")
        writer.write(chunk)
        await writer.drain()
        remaining -= len(chunk)


async def _tunnel(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter, remote_reader: asyncio.StreamReader, remote_writer: asyncio.StreamWriter) -> None:
    async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while chunk := await asyncio.wait_for(reader.read(64 * 1024), timeout=_IDLE_TIMEOUT):
                writer.write(chunk)
                await writer.drain()
        except (OSError, TimeoutError, asyncio.CancelledError):
            pass
        finally:
            with _suppress_oserror():
                writer.write_eof()

    tasks = [asyncio.create_task(pipe(client_reader, remote_writer)), asyncio.create_task(pipe(remote_reader, client_writer))]
    try:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=_TUNNEL_LIMIT)
    except TimeoutError:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class _suppress_oserror:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: object) -> bool:
        return True


async def handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    allowed_clients: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address] | None = None,
) -> None:
    remote_writer: asyncio.StreamWriter | None = None
    try:
        if allowed_clients is not None and not _peer_is_allowed(writer.get_extra_info("peername"), allowed_clients):
            _LOG.info("proxy connection rejected: unauthorized client")
            return
        raw = await _read_headers(reader)
        request_line, headers = _parse_headers(raw)
        try:
            method, target, version = request_line.split(b" ")
        except ValueError as exc:
            raise ProxyError("malformed request line") from exc
        if version not in (b"HTTP/1.0", b"HTTP/1.1"):
            raise ProxyError("unsupported HTTP version")
        if method.upper() == b"CONNECT":
            host, port = _parse_authority(target.decode("ascii"))
            if port not in (443,):
                raise ProxyError("CONNECT is permitted only on port 443")
            addresses = await _resolve(host, port)
            remote_reader, remote_writer = await _connect_pinned(addresses, port)
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await _tunnel(reader, writer, remote_reader, remote_writer)
            return
        if method.upper() not in {b"GET", b"HEAD", b"POST", b"PUT", b"PATCH", b"DELETE", b"OPTIONS"}:
            raise ProxyError("unsupported method")
        try:
            absolute = target.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ProxyError("invalid request target") from exc
        parsed = urlsplit(absolute)
        if parsed.scheme.lower() != "http" or not parsed.netloc or parsed.fragment:
            raise ProxyError("absolute-form HTTP URL required")
        if parsed.username is not None or parsed.password is not None:
            raise ProxyError("URL userinfo is forbidden")
        host, port = _parse_authority(parsed.netloc, default_port=80)
        demo = (host, port) in _DEMO_TARGETS
        if port != 80 and not demo:
            raise ProxyError("HTTP destination port is unsupported")
        if demo and port not in (3100, 3200):
            raise ProxyError("demo destination port is unsupported")
        addresses = await _resolve(host, port)
        remote_reader, remote_writer = await _connect_pinned(addresses, port)
        content_lengths = [value for name, value in headers if name == b"content-length"]
        transfer_encodings = [value.lower() for name, value in headers if name == b"transfer-encoding"]
        if len(content_lengths) > 1 or transfer_encodings:
            raise ProxyError("ambiguous or chunked request bodies are unsupported")
        body_length = 0
        if content_lengths:
            if not content_lengths[0].isdigit():
                raise ProxyError("invalid content length")
            body_length = int(content_lengths[0])
        if body_length > _BODY_LIMIT:
            raise ProxyError("request body is too large")
        origin_target = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
        outgoing = [(name, value) for name, value in headers if name not in (b"host", b"connection", b"proxy-connection")]
        normalized_host = f"[{host}]" if ":" in host else host
        host_value = f"{normalized_host}:{port}" if port != 80 else normalized_host
        outgoing.insert(0, (b"host", host_value.encode("ascii")))
        outgoing.append((b"connection", b"close"))
        remote_writer.write(method + b" " + origin_target.encode("ascii") + b" " + version + b"\r\n")
        remote_writer.writelines(name + b": " + value + b"\r\n" for name, value in outgoing)
        remote_writer.write(b"\r\n")
        await remote_writer.drain()
        await _copy_exact(reader, remote_writer, body_length)
        try:
            while chunk := await asyncio.wait_for(remote_reader.read(64 * 1024), timeout=_IDLE_TIMEOUT):
                writer.write(chunk)
                await writer.drain()
        except TimeoutError:
            raise ProxyError("upstream response timed out")
    except (ProxyError, UnicodeError, OSError, TimeoutError) as exc:
        _LOG.info("proxy request rejected or failed: %s", exc.__class__.__name__)
        if not writer.is_closing():
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            try:
                await writer.drain()
            except OSError:
                pass
    finally:
        if remote_writer is not None:
            remote_writer.close()
            try:
                await remote_writer.wait_closed()
            except OSError:
                pass
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def serve(host: str = "0.0.0.0", port: int = 3128, allowed_clients: Iterable[str] = ()) -> None:
    """Serve the bounded, fail-closed browser egress proxy until cancelled."""
    permitted = _normalize_clients(allowed_clients)
    server = await asyncio.start_server(
        lambda reader, writer: handle_client(reader, writer, permitted),
        host,
        port,
        limit=_HEADER_LIMIT,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=3128)
    parser.add_argument(
        "--allow-client",
        action="append",
        required=True,
        metavar="IP",
        help="source IP allowed to use the proxy; repeat for additional clients",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    asyncio.run(serve(args.host, args.port, args.allow_client))


if __name__ == "__main__":
    main()
