"""The MCP catalog: popular hosted servers a workspace connects in one step. Every server URL is
answered by the in-process MCP test server (`mcp_server` fixture), so nothing leaves the process."""

import httpx

from app.core import outbound
from tests.conftest import headers_of
from tests.test_hardening import _second_workspace


async def _catalog(client, headers) -> dict[str, dict]:
    r = await client.get("/api/tools/mcp-catalog", headers=headers)
    assert r.status_code == 200, r.text
    return {p["id"]: p for p in r.json()}


async def _connect(client, headers, provider, **body):
    return await client.post(f"/api/tools/mcp-catalog/{provider}/connect", headers=headers, json=body)


async def test_the_catalog_lists_the_popular_servers(client, owner):
    providers = await _catalog(client, owner)
    assert len(providers) == 20 and {"linear", "notion", "slack", "github", "shopify"} <= set(providers)
    assert providers["github"]["supports_access_token"] and not providers["linear"]["supports_access_token"]
    assert providers["shopify"]["fields"] == [{"name": "shop", "placeholder": "my-store", "allowed_values": []}]
    assert providers["intercom"]["fields"][0]["allowed_values"] == ["us", "eu"]
    assert all(p["server_id"] is None and not p["connected"] for p in providers.values())


async def test_a_token_connects_the_server_and_discovers_its_tools(client, owner, mcp_server, secret_key):
    r = await _connect(client, owner, "github", access_token="ghp_test")
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["connected"] is True and result["error"] is None and result["server_id"]
    assert "Bearer ghp_test" in mcp_server.auth

    server = (await client.get(f"/api/tools/mcp-servers/{result['server_id']}", headers=owner)).json()
    assert server["catalog_provider_id"] == "github" and server["name"] == "GitHub"
    assert server["url"] == "https://api.githubcopilot.com/mcp/" and server["auth_type"] == "bearer"
    assert {d["name"] for d in server["discovered"]} == {"get_order", "cancel_order"}
    assert "ghp_test" not in str(server)

    github = (await _catalog(client, owner))["github"]
    assert github["connected"] is True and github["server_id"] == result["server_id"]


async def test_connecting_again_updates_the_same_server(client, owner, mcp_server, secret_key):
    first = (await _connect(client, owner, "paddle", access_token="one")).json()
    second = (await _connect(client, owner, "paddle", access_token="two")).json()
    assert first["server_id"] == second["server_id"]
    servers = (await client.get("/api/tools/mcp-servers", headers=owner)).json()
    assert [s["catalog_provider_id"] for s in servers] == ["paddle"]
    assert mcp_server.auth[-1] == "Bearer two"


async def test_provider_fields_fill_in_the_endpoint(client, owner, mcp_server, secret_key):
    result = (await _connect(client, owner, "intercom", fields={"region": "us"}, access_token="t")).json()
    server = (await client.get(f"/api/tools/mcp-servers/{result['server_id']}", headers=owner)).json()
    assert server["url"] == "https://mcp.intercom.com/mcp"  # the US host has no region part


async def test_a_missing_or_unsafe_field_is_refused(client, owner):
    assert (await _connect(client, owner, "shopify")).status_code == 422
    assert (await _connect(client, owner, "shopify", fields={"shop": "evil.com/x"})).status_code == 422
    assert (await _connect(client, owner, "intercom", fields={"region": "mars"})).status_code == 422


async def test_a_token_for_a_provider_that_takes_none_is_refused(client, owner, secret_key):
    r = await _connect(client, owner, "linear", access_token="lin_test")
    assert r.status_code == 422
    assert (await client.get("/api/tools/mcp-servers", headers=owner)).json() == []


async def test_without_a_token_the_answer_says_what_is_needed(client, owner, secret_key, monkeypatch):
    # The vendors offer no OAuth sign-in here (every request answers 404).
    monkeypatch.setattr(outbound, "http_transport", lambda: httpx.MockTransport(lambda _: httpx.Response(404)))
    github = (await _connect(client, owner, "github")).json()
    assert github["connected"] is False and github["needs_access_token"] is True and github["error"]
    linear = (await _connect(client, owner, "linear")).json()
    assert linear["connected"] is False and linear["needs_access_token"] is False


async def test_an_unknown_provider_is_404(client, owner):
    assert (await _connect(client, owner, "nope", access_token="x")).status_code == 404


async def test_another_workspace_sees_its_own_catalog_state(client, owner, mcp_server, secret_key):
    await _connect(client, owner, "github", access_token="ghp_test")
    other = await _second_workspace(client)
    github = (await _catalog(client, other))["github"]
    assert github["server_id"] is None and github["connected"] is False


async def test_listing_needs_tools_read_and_connecting_needs_tools_manage(client, owner, teammate):
    agent = await teammate()
    assert (await client.get("/api/tools/mcp-catalog", headers=headers_of(agent))).status_code == 403
    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Tool viewer", "permissions": ["tools.read"]})
    ).json()["id"]
    await client.put(f"/api/roles/members/{agent['user_id']}", headers=owner, json={"role_ids": [role]})
    assert (await client.get("/api/tools/mcp-catalog", headers=headers_of(agent))).status_code == 200
    r = await _connect(client, headers_of(agent), "github", access_token="x")
    assert r.status_code == 403
