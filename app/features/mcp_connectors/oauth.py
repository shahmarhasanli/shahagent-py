"""MCP OAuth sign-in for remote servers, as a two-step web flow.

1. `start_sign_in` (staff, a request): probe the server without credentials; a 401 means it wants
   OAuth. Its protected-resource metadata names the authorization server, whose metadata gives the
   endpoints (discovery URLs and models from the `mcp` SDK). The client is the one pasted by staff,
   this deployment's platform app (`MCP_OAUTH_PLATFORM_CLIENTS`, e.g. Google), the one registered
   before, or a new one registered automatically (RFC 7591). A PKCE verifier and a nonce are saved
   encrypted on the server, and the authorize URL carries a signed `state` (workspace, server,
   nonce, 10 minutes).
2. `finish` (the vendor's redirect to the public callback): the state names the workspace, so the
   lookup is an ordinary workspace-bound session. The nonce must match, the code is exchanged with
   the verifier, and the tokens are saved encrypted. The pending sign-in is cleared first, so a
   state works once.

At call time `bearer` returns the access token and refreshes it when it expires within a minute.
One refresh per server runs at a time, and the tokens are read again inside the lock, so a second
caller reuses the first one's result (refresh tokens are often single-use). A refused refresh marks
the server "sign in again".

The SDK's `OAuthClientProvider` isn't used: it expects the redirect and the callback in one
process. Every request to the vendor goes through `outbound` (https, public addresses). No DB
session is open while the vendor answers. Tokens never reach logs or API responses.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets as pysecrets
import time
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import quote, urlencode, urlparse

import jwt
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, ProtectedResourceMetadata
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import outbound, secrets
from app.core.tenancy import tenant_session
from app.features.mcp_connectors.models import McpAuthType, McpServer
from app.security import create_mcp_oauth_state, decode_token

CALLBACK_PATH = "/api/tools/mcp-oauth/callback"
STATE_LIFETIME = timedelta(minutes=10)
REFRESH_MARGIN_S = 60
SIGN_IN_AGAIN = "The sign-in expired or was revoked. Sign in to this server again."
_PROTOCOL_VERSION = "2025-06-18"
_PROBE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": _PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "shahagent", "version": "1"},
    },
}
_AUTH_PARAM = re.compile(r'(\w+)="([^"]*)"')
_locks: dict[tuple[int, str], asyncio.Lock] = {}


class OAuthError(Exception):
    """Sign-in or token refresh failed. The message is safe to show to staff; `sign_in_again`
    means the saved sign-in can't be used any more."""

    def __init__(self, message: str, *, sign_in_again: bool = False):
        super().__init__(message)
        self.sign_in_again = sign_in_again


def redirect_uri() -> str:
    """Where vendors send the browser back to; register it with a vendor's OAuth app as is."""
    return get_settings().public_api_url.rstrip("/") + CALLBACK_PATH


def _seal(value: dict) -> str:
    return secrets.encrypt(json.dumps(value))


def _open(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        return json.loads(secrets.decrypt(value))
    except secrets.SecretsUnavailable as e:
        raise OAuthError(str(e)) from None


# ---------- discovery and registration ----------


@dataclass
class Discovery:
    needs_auth: bool
    config: dict | None = None  # issuer, endpoints, resource, scope, token auth methods
    registration_endpoint: str | None = None


async def _request(method: str, url: str, **kwargs) -> outbound.OutboundResponse:
    try:
        return await outbound.fetch(method, url, max_bytes=200_000, **kwargs)
    except outbound.BlockedDestination as e:
        raise OAuthError(f"Sign-in address not allowed: {e}") from None
    except outbound.OutboundError as e:
        raise OAuthError(f"Can't reach the sign-in server: {e}") from None


async def _json(url: str) -> dict | None:
    try:
        resp = await _request(
            "GET", url, headers={"Accept": "application/json", "MCP-Protocol-Version": _PROTOCOL_VERSION}
        )
    except OAuthError:
        return None  # one of several discovery URLs; the next may answer
    if resp.status != 200:
        return None
    try:
        data = json.loads(resp.text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _header(resp: outbound.OutboundResponse, name: str) -> str:
    return next((v for k, v in resp.headers.items() if k.lower() == name), "")


def _check_https(url: str) -> None:
    if urlparse(url).scheme != "https" and not get_settings().outbound_allow_private:
        raise OAuthError("The server's sign-in page must use https")


async def discover(url: str) -> Discovery:
    """What signing in to the MCP server at `url` takes. Raises OAuthError."""
    probe = await _request(
        "POST",
        url,
        headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": _PROTOCOL_VERSION},
        json=_PROBE,
    )
    if probe.status < 400:
        return Discovery(needs_auth=False)
    params = dict(_AUTH_PARAM.findall(_header(probe, "www-authenticate")))
    prm = None
    for candidate in build_protected_resource_metadata_discovery_urls(params.get("resource_metadata"), url):
        data = await _json(candidate)
        if data:
            try:
                prm = ProtectedResourceMetadata.model_validate(data)
                break
            except ValidationError:
                continue
    auth_server = str(prm.authorization_servers[0]) if prm else None
    metadata = None
    for candidate in build_oauth_authorization_server_metadata_discovery_urls(auth_server, url):
        data = await _json(candidate)
        if data:
            try:
                metadata = OAuthMetadata.model_validate(data)
                break
            except ValidationError:
                continue
    if metadata is None:
        raise OAuthError("This server doesn't publish OAuth sign-in details")
    if metadata.code_challenge_methods_supported and "S256" not in metadata.code_challenge_methods_supported:
        raise OAuthError("This server's sign-in doesn't support PKCE (S256)")
    _check_https(str(metadata.authorization_endpoint))
    scope = params.get("scope") or (" ".join(prm.scopes_supported) if prm and prm.scopes_supported else None)
    config = {
        "issuer": str(metadata.issuer),
        "authorization_endpoint": str(metadata.authorization_endpoint),
        "token_endpoint": str(metadata.token_endpoint),
        "resource": str(prm.resource) if prm else url,
        "scope": scope,
        "token_auth_methods": metadata.token_endpoint_auth_methods_supported or ["client_secret_basic"],
    }
    registration = str(metadata.registration_endpoint) if metadata.registration_endpoint else None
    return Discovery(needs_auth=True, config=config, registration_endpoint=registration)


async def register(registration_endpoint: str, config: dict) -> tuple[str, str | None, str]:
    """Register this deployment as a client (RFC 7591). Returns (client id, secret, token auth)."""
    methods = config.get("token_auth_methods") or []
    method = next((m for m in ("client_secret_post", "client_secret_basic", "none") if m in methods), "none")
    body = {
        "client_name": "ShahAgent",
        "redirect_uris": [redirect_uri()],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": method,
    }
    if config.get("scope"):
        body["scope"] = config["scope"]
    resp = await _request("POST", registration_endpoint, json=body, headers={"Accept": "application/json"})
    if resp.status not in (200, 201):
        raise OAuthError(f"The server refused to register ShahAgent as a client (HTTP {resp.status})")
    try:
        info = OAuthClientInformationFull.model_validate_json(resp.text)
    except ValidationError:
        raise OAuthError("The server's client registration answer can't be read") from None
    return info.client_id, info.client_secret, info.token_endpoint_auth_method or method


# ---------- the client of a server ----------


@dataclass(frozen=True)
class _Client:
    config: dict
    client_id: str
    secret: str | None

    @classmethod
    def of(cls, server: McpServer) -> "_Client":
        config = server.oauth or {}
        if not config.get("token_endpoint") or not server.oauth_client_id:
            raise OAuthError("Sign in to this server first", sign_in_again=True)
        source = config.get("client_source", "")
        if source.startswith("platform:"):
            secret = get_settings().mcp_oauth_platform_clients.get(source.split(":", 1)[1], {}).get("client_secret")
        else:
            try:
                secret = secrets.decrypt(server.oauth_client_secret) if server.oauth_client_secret else None
            except secrets.SecretsUnavailable as e:
                raise OAuthError(str(e)) from None
        return cls(config, server.oauth_client_id, secret)

    def token_request(self, form: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
        """(form, headers) with the client's authentication added."""
        form, headers = {**form, "client_id": self.client_id}, {"Accept": "application/json"}
        if self.config.get("resource"):
            form["resource"] = self.config["resource"]
        if self.secret and self.config.get("token_auth") == "client_secret_basic":
            pair = f"{quote(self.client_id, safe='')}:{quote(self.secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
            form.pop("client_id")
        elif self.secret:
            form["client_secret"] = self.secret
        return form, headers


async def _tokens(client: _Client, form: dict[str, str]) -> dict:
    """POST to the token endpoint. Returns {access_token, refresh_token, expires_at}."""
    data, headers = client.token_request(form)
    resp = await _request("POST", client.config["token_endpoint"], data=data, headers=headers)
    try:
        body = json.loads(resp.text)
    except ValueError:
        body = {}
    if resp.status >= 400 or not isinstance(body, dict) or not body.get("access_token"):
        reason = body.get("error") if isinstance(body, dict) else None
        if resp.status in (400, 401):
            raise OAuthError(f"The server refused the sign-in ({reason or resp.status})", sign_in_again=True)
        raise OAuthError(f"The sign-in server answered HTTP {resp.status}")
    expires_in = body.get("expires_in")
    return {
        "access_token": str(body["access_token"]),
        "refresh_token": body.get("refresh_token"),
        "expires_at": time.time() + float(expires_in) if isinstance(expires_in, int | float) else None,
    }


# ---------- signing in ----------


@dataclass
class SignIn:
    authorize_url: str | None = None  # open it in the browser to sign in
    needs_client: bool = False  # no automatic registration: paste a client set up with redirect_uri
    connected_without_auth: bool = False  # the server answered without credentials
    error: str | None = None


def _begin(server: McpServer, tenant_id: str) -> str:
    """Save a PKCE verifier and nonce on the server; the authorize URL to open."""
    verifier = pysecrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    nonce = pysecrets.token_urlsafe(16)
    server.oauth_pending = _seal({"verifier": verifier, "nonce": nonce})
    config = server.oauth or {}
    params = {
        "response_type": "code",
        "client_id": server.oauth_client_id,
        "redirect_uri": redirect_uri(),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": create_mcp_oauth_state(server.id, tenant_id, nonce, STATE_LIFETIME),
    }
    if config.get("scope"):
        params["scope"] = config["scope"]
    if config.get("resource"):
        params["resource"] = config["resource"]
    endpoint = config["authorization_endpoint"]
    return endpoint + ("&" if "?" in endpoint else "?") + urlencode(params)


async def start_sign_in(
    db: AsyncSession,
    server: McpServer,
    tenant_id: str,
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
    platform: str | None = None,
    url: str | None = None,
) -> SignIn:
    """Find out how to sign in to `server` and set it up. Commits first: no DB connection is held
    while the vendor answers. The caller adds a new server to the session and commits after."""
    if not secrets.available():
        return SignIn(error="Sign-in can't be saved: SECRETS_ENCRYPTION_KEY is not set")
    url = url or server.url  # a new address is applied only once sign-in can start
    previous = dict(server.oauth or {})
    await db.commit()
    try:
        found = await discover(url)
        if not found.needs_auth:
            server.url, server.auth_type = url, McpAuthType.NONE
            server.oauth_tokens = server.oauth_pending = None
            return SignIn(connected_without_auth=True)
        config = found.config or {}
        platform_app = get_settings().mcp_oauth_platform_clients.get(platform or "", {})
        if client_id:
            source, secret = "pasted", client_secret
            token_auth = "client_secret_post" if client_secret else "none"
        elif platform_app.get("client_id"):
            client_id, secret, source = platform_app["client_id"], None, f"platform:{platform}"
            token_auth = "client_secret_post"
        elif (
            server.oauth_client_id
            and previous.get("client_source") in ("pasted", "registered")
            and previous.get("issuer") in (None, config["issuer"])
        ):
            client_id, source = server.oauth_client_id, previous["client_source"]
            secret = secrets.decrypt(server.oauth_client_secret) if server.oauth_client_secret else None
            token_auth = previous.get("token_auth", "client_secret_post")
        elif found.registration_endpoint:
            client_id, secret, token_auth = await register(found.registration_endpoint, config)
            source = "registered"
        else:
            return SignIn(needs_client=True)
    except OAuthError as e:
        return SignIn(error=str(e))
    if url != server.url:
        server.url, server.oauth_tokens = url, None  # another server: its tokens don't apply
    server.auth_type = McpAuthType.OAUTH
    server.oauth = {**config, "token_auth": token_auth, "client_source": source}
    server.oauth_client_id = client_id
    server.oauth_client_secret = secrets.encrypt(secret) if secret and not source.startswith("platform:") else None
    return SignIn(authorize_url=_begin(server, tenant_id))


@dataclass
class Finished:
    tenant_id: str
    server_id: str


async def finish(state: str, code: str) -> Finished:
    """Complete a sign-in from the vendor's redirect. Raises OAuthError."""
    try:
        claims = decode_token(state, "mcp_oauth")
    except jwt.InvalidTokenError:
        raise OAuthError("This sign-in link is invalid or expired. Start again from ShahAgent.") from None
    tenant_id, server_id = claims["tid"], claims["sub"]
    async with tenant_session(tenant_id) as db:
        server = await db.get(McpServer, server_id)
        pending = _open(server.oauth_pending) if server else None
        if server is None or pending is None or not hmac.compare_digest(pending["nonce"], claims.get("nonce", "")):
            raise OAuthError("This sign-in was already used or replaced. Start again from ShahAgent.")
        client = _Client.of(server)
        server.oauth_pending = None  # a state works once
        await db.commit()
    tokens = await _tokens(
        client,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(),
            "code_verifier": pending["verifier"],
        },
    )
    async with tenant_session(tenant_id) as db:
        server = await db.get(McpServer, server_id)
        if server is None:
            raise OAuthError("The server was deleted during sign-in")
        server.oauth_tokens, server.last_error = _seal(tokens), None
        await db.commit()
    return Finished(tenant_id, server_id)


# ---------- at call time ----------


def _fresh(tokens: dict) -> bool:
    expires_at = tokens.get("expires_at")
    return expires_at is None or expires_at - time.time() > REFRESH_MARGIN_S


async def mark_sign_in_again(tenant_id: str, server_id: str, message: str = SIGN_IN_AGAIN) -> None:
    async with tenant_session(tenant_id) as db:
        server = await db.get(McpServer, server_id)
        if server is not None:
            server.last_error = message
            await db.commit()


async def bearer(ref) -> str:
    """The access token for a call (`ref` is a service.ServerRef), refreshed when needed."""
    tokens = _open(ref.oauth_tokens)
    if tokens is None:
        raise OAuthError("Sign in to this server first", sign_in_again=True)
    if _fresh(tokens):
        return tokens["access_token"]
    lock = _locks.setdefault((id(asyncio.get_running_loop()), ref.server_id), asyncio.Lock())
    async with lock:
        async with tenant_session(ref.tenant_id) as db:  # another call may have refreshed already
            server = await db.get(McpServer, ref.server_id)
            tokens = _open(server.oauth_tokens) if server else None
            client = _Client.of(server) if tokens else None
        if tokens is None or client is None:
            raise OAuthError("Sign in to this server first", sign_in_again=True)
        if _fresh(tokens):
            return tokens["access_token"]
        if not tokens.get("refresh_token"):
            await mark_sign_in_again(ref.tenant_id, ref.server_id)
            raise OAuthError(SIGN_IN_AGAIN, sign_in_again=True)
        try:
            new = await _tokens(client, {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        except OAuthError as e:
            if e.sign_in_again:
                await mark_sign_in_again(ref.tenant_id, ref.server_id)
                raise OAuthError(SIGN_IN_AGAIN, sign_in_again=True) from None
            raise
        new["refresh_token"] = new.get("refresh_token") or tokens["refresh_token"]
        async with tenant_session(ref.tenant_id) as db:
            server = await db.get(McpServer, ref.server_id)
            if server is not None:
                server.oauth_tokens = _seal(new)
                await db.commit()
        return new["access_token"]
