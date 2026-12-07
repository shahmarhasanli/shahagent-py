"""MCP OAuth sign-in: discovery, client registration, PKCE, the public callback and token refresh.
The vendor (MCP probe, metadata, registration and token endpoints) is an httpx mock; the MCP calls
themselves go to the in-process MCP test server (`mcp_server` fixture)."""

import asyncio
import base64
import hashlib
import json
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.config import get_settings
from app.core import outbound
from app.core.tenancy import tenant_session
from app.features.mcp_connectors import oauth
from app.features.mcp_connectors.models import McpServer
from app.security import create_mcp_oauth_state

AUTH = "https://auth.vendor.example"
CALLBACK = "/api/tools/mcp-oauth/callback"


class _Vendor:
    """An MCP vendor's sign-in: every MCP host asks for OAuth and points at one authorization server."""

    def __init__(self):
        self.registration = True  # offers automatic client registration
        self.open = False  # the MCP server needs no sign-in
        self.refuse_refresh = False
        self.expires_in = 3600
        self.challenges: dict[str, str] = {}  # code -> PKCE challenge, from the authorize URL
        self.token_forms: list[dict] = []
        self.refreshes = 0
        self.issued = 0

    def _tokens(self) -> httpx.Response:
        self.issued += 1
        n = self.issued
        body = {"access_token": f"at-{n}", "refresh_token": f"rt-{n}", "expires_in": self.expires_in}
        return httpx.Response(200, json={**body, "token_type": "Bearer"})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url, path = request.url, request.url.path
        if url.host == "auth.vendor.example":
            if path == "/.well-known/oauth-authorization-server":
                metadata = {
                    "issuer": AUTH,
                    "authorization_endpoint": f"{AUTH}/authorize",
                    "token_endpoint": f"{AUTH}/token",
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_methods_supported": ["client_secret_post", "none"],
                }
                if self.registration:
                    metadata["registration_endpoint"] = f"{AUTH}/register"
                return httpx.Response(200, json=metadata)
            if path == "/register" and self.registration:
                sent = json.loads(request.content)
                return httpx.Response(
                    201,
                    json={
                        "client_id": "cid-1",
                        "client_secret": "csecret-1",
                        "token_endpoint_auth_method": sent["token_endpoint_auth_method"],
                        "redirect_uris": sent["redirect_uris"],
                    },
                )
            if path == "/token":
                form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
                self.token_forms.append(form)
                if form["grant_type"] == "authorization_code":
                    verifier = form.get("code_verifier", "")
                    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                    if self.challenges.get(form["code"]) != digest:
                        return httpx.Response(400, json={"error": "invalid_grant"})
                    return self._tokens()
                if form["grant_type"] == "refresh_token":
                    if self.refuse_refresh:
                        return httpx.Response(400, json={"error": "invalid_grant"})
                    self.refreshes += 1
                    return self._tokens()
            return httpx.Response(404)
        # an MCP vendor host
        if request.method == "POST":
            if self.open:
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}})
            prm = f"https://{url.host}/.well-known/oauth-protected-resource{path}"
            return httpx.Response(401, headers={"WWW-Authenticate": f'Bearer resource_metadata="{prm}"'})
        if path.startswith("/.well-known/oauth-protected-resource"):
            resource = f"https://{url.host}{path.removeprefix('/.well-known/oauth-protected-resource')}"
            return httpx.Response(
                200, json={"resource": resource, "authorization_servers": [AUTH], "scopes_supported": ["read"]}
            )
        return httpx.Response(404)

    def approve(self, authorize_url: str, code: str = "good-code") -> dict:
        """What the vendor's sign-in page does: remember the challenge, send back code and state."""
        query = {k: v[0] for k, v in parse_qs(urlparse(authorize_url).query).items()}
        self.challenges[code] = query["code_challenge"]
        return {"code": code, "state": query["state"]}


@pytest.fixture
def vendor(monkeypatch) -> _Vendor:
    v = _Vendor()
    monkeypatch.setattr(outbound, "http_transport", lambda: httpx.MockTransport(v))
    return v


async def _connect(client, headers, provider="linear", **body) -> dict:
    r = await client.post(f"/api/tools/mcp-catalog/{provider}/connect", headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def _sign_in(client, headers, vendor, provider="linear") -> dict:
    started = await _connect(client, headers, provider)
    r = await client.get(CALLBACK, params=vendor.approve(started["authorize_url"]))
    assert r.status_code == 200, r.text
    return (await client.get(f"/api/tools/mcp-servers/{started['server_id']}", headers=headers)).json()


async def _expire_tokens(owner, server_id: str) -> None:
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        server = await db.get(McpServer, server_id)
        tokens = oauth._open(server.oauth_tokens)
        server.oauth_tokens = oauth._seal({**tokens, "expires_at": time.time() - 1})
        await db.commit()


async def test_connect_answers_a_pkce_authorize_url(client, owner, vendor, secret_key):
    started = await _connect(client, owner)
    assert started["connected"] is False and started["server_id"]
    url = urlparse(started["authorize_url"])
    query = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{AUTH}/authorize"
    assert query["client_id"] == "cid-1" and query["code_challenge_method"] == "S256"
    assert query["redirect_uri"] == get_settings().public_api_url + CALLBACK
    assert query["resource"] == "https://mcp.linear.app/mcp" and query["scope"] == "read"
    assert len(query["code_challenge"]) == 43 and query["state"]


async def test_the_callback_saves_the_sign_in_and_discovers_tools(client, owner, vendor, mcp_server, secret_key):
    server = await _sign_in(client, owner, vendor)
    assert server["auth_type"] == "oauth" and server["oauth_connected"] is True and server["last_error"] is None
    assert {d["name"] for d in server["discovered"]} == {"get_order", "cancel_order"}
    assert "Bearer at-1" in mcp_server.auth
    form = vendor.token_forms[0]
    assert form["client_secret"] == "csecret-1" and form["redirect_uri"].endswith(CALLBACK)
    for secret in ("at-1", "rt-1", "csecret-1"):
        assert secret not in json.dumps(server)
    linear = {p["id"]: p for p in (await client.get("/api/tools/mcp-catalog", headers=owner)).json()}["linear"]
    assert linear["connected"] is True


async def test_the_callback_page_speaks_azerbaijani(client, owner, vendor, mcp_server, secret_key):
    started = await _connect(client, owner)
    r = await client.get(CALLBACK, params=vendor.approve(started["authorize_url"]), headers={"Accept-Language": "az"})
    assert r.status_code == 200 and "Qoşuldu" in r.text


async def test_a_state_works_once_and_cant_be_forged_or_expired(client, owner, vendor, mcp_server, secret_key):
    started = await _connect(client, owner)
    answer = vendor.approve(started["authorize_url"])
    assert (await client.get(CALLBACK, params=answer)).status_code == 200
    assert (await client.get(CALLBACK, params=answer)).status_code == 400  # already used
    assert (await client.get(CALLBACK, params={**answer, "state": answer["state"] + "x"})).status_code == 400
    expired = create_mcp_oauth_state(started["server_id"], owner["X-Tenant-Id"], "n", timedelta(seconds=-5))
    assert (await client.get(CALLBACK, params={"code": "good-code", "state": expired})).status_code == 400
    assert (await client.get(CALLBACK, params={"error": "access_denied"})).status_code == 400


async def test_a_wrong_pkce_verifier_is_refused(client, owner, vendor, secret_key):
    started = await _connect(client, owner)
    answer = vendor.approve(started["authorize_url"])
    vendor.challenges[answer["code"]] = "not-the-challenge"
    assert (await client.get(CALLBACK, params=answer)).status_code == 400
    server = (await client.get(f"/api/tools/mcp-servers/{started['server_id']}", headers=owner)).json()
    assert server["oauth_connected"] is False


async def test_an_expired_token_is_refreshed_once_for_concurrent_calls(client, owner, vendor, mcp_server, secret_key):
    server = await _sign_in(client, owner, vendor)
    await _expire_tokens(owner, server["id"])
    tests = await asyncio.gather(
        *(client.post(f"/api/tools/mcp-servers/{server['id']}/test", headers=owner) for _ in range(2))
    )
    assert all(t.json()["ok"] for t in tests)
    assert vendor.refreshes == 1 and mcp_server.auth[-1] == "Bearer at-2"


async def test_a_refused_refresh_asks_to_sign_in_again(client, owner, vendor, mcp_server, secret_key):
    server = await _sign_in(client, owner, vendor)
    await _expire_tokens(owner, server["id"])
    vendor.refuse_refresh = True
    test = (await client.post(f"/api/tools/mcp-servers/{server['id']}/test", headers=owner)).json()
    assert test["ok"] is False and "Sign in" in test["error"]
    detail = (await client.get(f"/api/tools/mcp-servers/{server['id']}", headers=owner)).json()
    assert "Sign in" in detail["last_error"]

    vendor.refuse_refresh = False
    r = await client.post(f"/api/tools/mcp-servers/{server['id']}/oauth/start", headers=owner)
    again = r.json()
    assert again["authorize_url"] and again["server_id"] == server["id"]
    assert (await client.get(CALLBACK, params=vendor.approve(again["authorize_url"], "code-2"))).status_code == 200


async def test_without_registration_a_pasted_client_is_used(client, owner, vendor, secret_key):
    vendor.registration = False
    first = await _connect(client, owner)
    assert first["needs_oauth_client"] is True and first["redirect_uri"].endswith(CALLBACK)
    assert first["authorize_url"] is None
    assert (await client.get("/api/tools/mcp-servers", headers=owner)).json() == []  # nothing half-made

    second = await _connect(client, owner, oauth_client_id="pasted-id", oauth_client_secret="pasted-secret")
    query = parse_qs(urlparse(second["authorize_url"]).query)
    assert query["client_id"] == ["pasted-id"]


async def test_the_platform_app_signs_in_to_google(client, owner, vendor, mcp_server, secret_key, monkeypatch):
    vendor.registration = False
    platform = {"google": {"client_id": "g-id", "client_secret": "g-secret"}}
    monkeypatch.setattr(get_settings(), "mcp_oauth_platform_clients", platform)
    gmail = {p["id"]: p for p in (await client.get("/api/tools/mcp-catalog", headers=owner)).json()}["gmail"]
    assert gmail["platform_sign_in_available"] is True
    started = await _connect(client, owner, "gmail")
    assert parse_qs(urlparse(started["authorize_url"]).query)["client_id"] == ["g-id"]
    assert (await client.get(CALLBACK, params=vendor.approve(started["authorize_url"]))).status_code == 200
    assert vendor.token_forms[-1]["client_secret"] == "g-secret"


async def test_a_server_that_needs_no_sign_in_connects_at_once(client, owner, vendor, mcp_server, secret_key):
    vendor.open = True
    result = await _connect(client, owner)
    assert result["connected"] is True and result["authorize_url"] is None
    server = (await client.get(f"/api/tools/mcp-servers/{result['server_id']}", headers=owner)).json()
    assert server["auth_type"] == "none"


async def test_a_custom_server_can_sign_in_with_oauth(client, owner, vendor, mcp_server, secret_key):
    r = await client.post(
        "/api/tools/mcp-servers",
        headers=owner,
        json={"name": "Custom", "url": "https://mcp.custom.example/mcp", "auth_type": "oauth"},
    )
    assert r.status_code == 201, r.text
    server = r.json()
    started = (await client.post(f"/api/tools/mcp-servers/{server['id']}/oauth/start", headers=owner)).json()
    assert started["authorize_url"]
    assert (await client.get(CALLBACK, params=vendor.approve(started["authorize_url"]))).status_code == 200
    detail = (await client.get(f"/api/tools/mcp-servers/{server['id']}", headers=owner)).json()
    assert detail["oauth_connected"] is True


async def test_starting_sign_in_needs_tools_manage_and_the_workspace(client, owner, teammate, vendor, secret_key):
    from tests.conftest import headers_of
    from tests.test_hardening import _second_workspace

    started = await _connect(client, owner)
    agent = await teammate()
    path = f"/api/tools/mcp-servers/{started['server_id']}/oauth/start"
    assert (await client.post(path, headers=headers_of(agent))).status_code == 403
    assert (await client.post(path, headers=await _second_workspace(client))).status_code == 404
