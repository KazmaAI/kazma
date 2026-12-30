"""Connect-to-IP / Host+SNI-original transport for SSRF pin-IP (audit H-7).

Used on **direct** connections (no proxy): here the socket goes to
the checked address. Through a proxy the socket goes to the proxy, which is
asked for the checked address instead (``web_acquire.endpoint_transport``).

The pin map is a live dict so redirect hops can add hosts without
rebuilding the client.
"""

from __future__ import annotations

import asyncio
import ipaddress
from asyncio.staggered import staggered_race
from functools import partial
from typing import Any

import httpcore
import httpx

from kazma_core.security.ssrf import SSRFError, _is_blocked_ip, checked_server_addresses, own_network_ip

__all__ = ["PinHostAsyncTransport"]


def _validated_pin(pins: dict[str, str], host: str, *, own: bool = False) -> str:
    pin = pins.get(host.lower())
    if not pin:
        raise SSRFError(f"Blocked URL: no validated IP pin for '{host}'.")
    try:
        address = ipaddress.ip_address(pin)
    except ValueError as exc:
        raise SSRFError("Blocked URL: invalid IP pin.") from exc
    if own and not own_network_ip(address):
        raise SSRFError("Blocked URL: expected an own-network IP pin.")
    if not own and _is_blocked_ip(address):
        raise SSRFError("Blocked URL: private IP pin.")
    return str(address)


class _PinnedStream(httpcore.AsyncNetworkStream):
    """Keep socket provenance across TLS wrapping and connection reuse."""

    def __init__(self, stream: httpcore.AsyncNetworkStream, pin: str) -> None:
        self.stream = stream
        self.pin = pin

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self.stream.read(max_bytes, timeout=timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self.stream.write(buffer, timeout=timeout)

    async def aclose(self) -> None:
        await self.stream.aclose()

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        stream = await self.stream.start_tls(
            ssl_context, server_hostname=server_hostname, timeout=timeout,
        )
        return _PinnedStream(stream, self.pin)

    def get_extra_info(self, info: str) -> Any:
        if info == "kazma_pinned_ip":
            return self.pin
        return self.stream.get_extra_info(info)


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, transport: PinHostAsyncTransport, backend: httpcore.AsyncNetworkBackend):
        self.transport = transport
        self.backend = backend

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            async with asyncio.timeout(timeout):  # the lookup and every address together
                pins = await self._addresses(host)
                # As anyio does for a name: the next address starts after 250 ms, or when one fails.
                stream, index, failed = await staggered_race([
                    partial(self.backend.connect_tcp, pin, port, local_address=local_address, socket_options=socket_options)
                    for pin in pins], 0.25)
        except TimeoutError:
            raise httpcore.ConnectTimeout("The server did not answer in time.") from None
        if index is None:
            raise next(exc for exc in failed if exc is not None)
        return _PinnedStream(stream, pins[index])

    async def _addresses(self, host: str) -> tuple[str, ...]:
        if not self.transport.server_host:
            return self.transport.checked_pins(host)
        # A configured MCP server: looked up for each new socket, never for one the pool still has.
        if host != self.transport.server_host:
            raise SSRFError("Unexpected server host.")
        try:
            return await asyncio.to_thread(checked_server_addresses, str(httpx.URL(scheme="https", host=host)))
        except SSRFError as exc:
            raise httpcore.ConnectError(str(exc)) from None

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise SSRFError("Blocked URL: Unix sockets cannot enforce public IP pins.")

    async def sleep(self, seconds: float) -> None:
        await self.backend.sleep(seconds)


class PinHostAsyncTransport(httpx.AsyncHTTPTransport):
    """Pin the socket destination while retaining the logical pool/TLS origin.

    ``pins`` maps hostname (lowercased) → IPv4/IPv6 string. Missing hosts
    are refused. A configured server instead names one allowed host, whose
    addresses are looked up and checked each time the pool needs a new socket.
    """

    def __init__(self, pins: dict[str, str], *, server_host: str = "", own: bool = False,
                 alternatives: tuple[str, ...] = (), **kwargs: Any) -> None:
        if kwargs.get("proxy") is not None or kwargs.get("uds") is not None:
            raise SSRFError("IP pinning requires a direct TCP transport.")
        super().__init__(**kwargs)
        self.pins = pins
        self.server_host, self.own, self.alternatives = server_host, own, alternatives
        # HTTPX exposes no network_backend parameter. This is the single
        # compatibility seam to its httpcore pool; do not rewrite request URLs:
        # doing so merges different TLS origins sharing an IP into one pool.
        self._pool._network_backend = _PinnedBackend(self, self._pool._network_backend)

    def checked_pins(self, host: str) -> tuple[str, ...]:
        first = _validated_pin(self.pins, host, own=self.own)
        return (first, *(_validated_pin({host: ip}, host, own=self.own) for ip in self.alternatives))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.raw_host.decode("ascii")
        if host and not self.server_host:  # no host: httpx says what the address lacks
            self.checked_pins(host)
        headers = httpx.Headers(request.headers)
        # The URL remains the logical origin. Preserve its HTTP authority
        # (including a non-default port and IPv6 brackets) independently of
        # the connect IP; TLS SNI below uses only the hostname.
        if host and "host" not in headers:
            headers["host"] = httpx.Request(request.method, request.url).headers["host"]
        extensions = dict(request.extensions)
        extensions["sni_hostname"] = host
        pinned = httpx.Request(
            request.method,
            request.url,
            headers=headers,
            extensions=extensions,
            stream=request.stream,
        )
        response = await super().handle_async_request(pinned)
        stream = response.extensions.get("network_stream")
        if stream is not None:
            # Attest the connection's actual pin, never a newer map entry on
            # a reused socket. Live peer checks still take precedence.
            pin = stream.get_extra_info("kazma_pinned_ip")
            if pin:
                response.extensions["kazma_pinned_ip"] = pin
        return response
