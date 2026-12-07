"""Outbound HTTP to addresses a workspace chose (its MCP servers and APIs).

A workspace types the URL, so a request must not reach this server's own network (SSRF): cloud
metadata at 169.254.169.254, the database, other internal services. Every request, including
each redirect, goes through `check_url`:

- https only, with the host resolved and every address it resolves to checked: private,
  loopback, link-local, multicast, reserved and other non-public addresses are refused;
- `OUTBOUND_ALLOW_PRIVATE=true` lifts both rules, for local development only.

Use `guarded_client()` for every such call (the MCP client takes it as its httpx client too), and
`fetch()` for a one-shot request with a timeout and a response size cap. `trust_env` is off, so a
proxy set in the environment can't route around the check.

Limit: the address is checked, then httpx resolves the host again to connect. A DNS server that
answers differently the second time (DNS rebinding) could still slip through. Pinning the checked
address in the transport closes that; do it before exposing this to untrusted workspaces at scale.
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from app.config import get_settings

if TYPE_CHECKING:
    import httpx2


class BlockedDestination(Exception):
    """The URL points somewhere this server may not call. Safe to show to staff."""


class OutboundError(Exception):
    """The destination couldn't be reached (DNS, connection, timeout). Safe to show to staff."""

    def __init__(self, message: str, *, timeout: bool = False):
        super().__init__(message)
        self.timeout = timeout


def http_transport() -> httpx.AsyncBaseTransport | None:
    """Transport for outbound clients; None uses the network (tests pass a mock)."""
    return None


def mcp_transport() -> "httpx2.AsyncBaseTransport | None":
    """Transport for MCP clients (the MCP SDK uses httpx2); None uses the network (tests pass an
    in-process server)."""
    return None


def _mocked() -> bool:
    return http_transport() is not None or mcp_transport() is not None


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast or ip.is_reserved


async def check_url(url: str | httpx.URL) -> None:
    """Raise BlockedDestination unless the URL is https to a public address."""
    url = httpx.URL(str(url))
    if url.scheme not in ("http", "https") or not url.host:
        raise BlockedDestination("Only http(s) URLs with a host are allowed")
    if get_settings().outbound_allow_private:
        return
    if url.scheme != "https":
        raise BlockedDestination("Only https:// URLs are allowed")
    try:
        addresses = [ipaddress.ip_address(url.host)]
    except ValueError:
        if _mocked():
            return  # tests: the mock transport never touches the network
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise OutboundError(f"Can't resolve {url.host}") from e
        addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    if not addresses or any(_blocked(ip) for ip in addresses):
        raise BlockedDestination(f"{url.host} is a private or reserved address")


async def _check_request(request) -> None:  # httpx.Request or httpx2.Request
    await check_url(str(request.url))


def guarded_client(*, timeout: float | None = None, **kwargs) -> httpx.AsyncClient:
    """An httpx client that checks every request and redirect with `check_url`."""
    s = get_settings()
    return httpx.AsyncClient(
        timeout=timeout or s.outbound_timeout_seconds,
        follow_redirects=True,
        max_redirects=s.outbound_max_redirects,
        event_hooks={"request": [_check_request]},
        transport=http_transport(),
        trust_env=False,
        **kwargs,
    )


def guarded_mcp_client(*, headers: dict[str, str] | None = None, timeout: float | None = None) -> "httpx2.AsyncClient":
    """The same guard for the MCP SDK's client. The SDK follows only same-origin redirects itself,
    and every request it sends is checked."""
    import httpx2  # comes with the mcp package

    s = get_settings()
    return httpx2.AsyncClient(
        headers=headers,
        timeout=httpx2.Timeout(timeout or s.outbound_timeout_seconds, read=timeout or s.outbound_timeout_seconds),
        event_hooks={"request": [_check_request]},
        transport=mcp_transport(),
        trust_env=False,
    )


@dataclass
class OutboundResponse:
    status: int
    headers: dict[str, str]
    text: str
    truncated: bool  # the body was longer than the cap and was cut


async def fetch(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict | None = None,
    json: object = None,
    data: dict[str, str] | None = None,  # a form-encoded body (OAuth token requests)
    timeout_s: float | None = None,
    max_bytes: int | None = None,
) -> OutboundResponse:
    """One request through the guard. Reads at most `max_bytes` of the body (default
    OUTBOUND_MAX_RESPONSE_BYTES). Raises BlockedDestination or OutboundError."""
    limit = max_bytes or get_settings().outbound_max_response_bytes
    try:
        async with guarded_client(timeout=timeout_s) as client:
            async with client.stream(method, url, headers=headers, params=params, json=json, data=data) as resp:
                body, truncated = bytearray(), False
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        del body[limit:]
                        truncated = True
                        break
                text = bytes(body).decode(resp.encoding or "utf-8", errors="replace")
                return OutboundResponse(resp.status_code, dict(resp.headers), text, truncated)
    except httpx.TimeoutException as e:
        raise OutboundError("The request timed out", timeout=True) from e
    except httpx.TooManyRedirects as e:
        raise OutboundError("Too many redirects") from e
    except httpx.HTTPError as e:
        raise OutboundError(f"Request failed: {type(e).__name__}") from e
