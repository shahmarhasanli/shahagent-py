"""MCP servers: connect, test, discover, import and publish tools the AI then calls. Runs against a
real MCP server inside the test process (no network)."""

import asyncio

import httpx2
import pytest
from cryptography.fernet import Fernet
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from sqlalchemy import select

from app.config import get_settings
from app.core import outbound
from app.core.tenancy import tenant_session
from app.features.ai.models import AiToolRule
from tests.conftest import headers_of, response, text_block, tool_block
from tests.test_agent_tools import _reply, _results, _start
from tests.test_ai_drafts import _conversation, _draft, _offered
from tests.test_hardening import _second_workspace

URL = "https://mcp.example.com/mcp"
GET_ORDER = "orders_get_order"


class _Recorder:
    """ASGI wrapper that remembers the Authorization header of each request to the MCP server."""

    def __init__(self, app):
        self.app, self.auth = app, []

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            self.auth.append(dict(scope["headers"]).get(b"authorization", b"").decode())
        await self.app(scope, receive, send)


@pytest.fixture
async def mcp_server(monkeypatch):
    server = MCPServer("orders")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def get_order(order_id: str) -> str:
        """Look up an order by its id."""
        return f"order {order_id} shipped"

    @server.tool()
    def cancel_order(order_id: str) -> str:
        """Cancel an order."""
        if order_id == "X":
            raise ValueError("order X can't be cancelled")
        return f"order {order_id} cancelled"

    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    recorder = _Recorder(app)
    monkeypatch.setattr(outbound, "mcp_transport", lambda: httpx2.ASGITransport(app=recorder))
    # The server's lifespan must start and stop in one task; pytest runs fixture setup and
    # teardown in different ones, so a background task holds it open.
    started, stop = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(hold())
    await started.wait()
    yield recorder
    stop.set()
    await task


@pytest.fixture
def secret_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", Fernet.generate_key().decode())


async def _connect(client, headers, **extra) -> dict:
    r = await client.post("/api/tools/mcp-servers", headers=headers, json={"name": "Orders", "url": URL, **extra})
    assert r.status_code == 201, r.text
    return r.json()


async def _import(client, headers, server, names=("get_order",), **body) -> list[dict]:
    r = await client.post(f"/api/tools/mcp-servers/{server['id']}/discover", headers=headers)
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/api/tools/mcp-servers/{server['id']}/import", headers=headers, json={"names": list(names), **body}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_server_is_tested_discovered_and_its_tools_imported(client, owner, mcp_server):
    server = await _connect(client, owner)
    assert server["slug"] == "orders" and server["has_credential"] is False

    test = (await client.post(f"/api/tools/mcp-servers/{server['id']}/test", headers=owner)).json()
    assert test == {
        "ok": True,
        "error": None,
        "server_name": "orders",
        "server_version": test["server_version"],
        "tool_count": 2,
    }

    detail = (await client.post(f"/api/tools/mcp-servers/{server['id']}/discover", headers=owner)).json()
    found = {d["name"]: d for d in detail["discovered"]}
    assert found["get_order"]["read_only"] is True and found["cancel_order"]["read_only"] is False
    assert found["get_order"]["input_schema"]["required"] == ["order_id"]

    (tool,) = await _import(client, owner, server)
    assert tool["name"] == GET_ORDER and tool["published"] is False
    assert tool["use_cases"] == ["staff"]  # nothing reaches customers without a choice
    assert tool["read_only"] is True and tool["strict"] is False

    (listed,) = (await client.get("/api/tools/mcp-servers", headers=owner)).json()
    assert listed["tool_count"] == 1 and listed["published_count"] == 0 and listed["last_error"] is None


async def test_a_published_tool_is_called_by_the_ai_in_a_draft(client, owner, fake_claude, mcp_server):
    server = await _connect(client, owner)
    (tool,) = await _import(client, owner, server)
    _, conv = await _conversation(client, owner)

    fake = fake_claude(response([text_block("Draft")]))
    assert (await _draft(client, owner, conv)).status_code == 200
    assert GET_ORDER not in _offered(fake.calls[0])  # not published yet

    await client.patch(f"/api/tools/mcp-tools/{tool['id']}", headers=owner, json={"published": True})
    fake = fake_claude(
        response([tool_block("t1", GET_ORDER, {"order_id": "A-1"})], stop_reason="tool_use"),
        response([text_block("Your order A-1 has shipped.")]),
    )
    assert (await _draft(client, owner, conv)).status_code == 200
    ((result, is_error),) = _results(fake.calls[1])
    assert not is_error and "order A-1 shipped" in result


async def test_a_tool_reaches_customer_chats_only_when_enabled_for_them(client, owner, fake_claude, mcp_server):
    server = await _connect(client, owner)
    (tool,) = await _import(client, owner, server, publish=True)
    _, conv = await _start(client, owner)
    fake = fake_claude(response([text_block("Hi!")]), response([text_block("Hi again!")]))
    await _reply(client, owner, conv)
    assert GET_ORDER not in _offered(fake.calls[0])

    await client.patch(f"/api/tools/mcp-tools/{tool['id']}", headers=owner, json={"use_cases": ["customer", "staff"]})
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "And now?", "auto_reply": False}
    )
    await _reply(client, owner, conv)
    assert GET_ORDER in _offered(fake.calls[1])


async def test_an_error_the_tool_reports_comes_back_as_a_failed_test(client, owner, mcp_server):
    server = await _connect(client, owner)
    (tool,) = await _import(client, owner, server, names=("cancel_order",))
    assert tool["read_only"] is False
    r = await client.post(
        f"/api/tools/mcp-tools/{tool['id']}/test", headers=owner, json={"arguments": {"order_id": "X"}}
    )
    assert r.status_code == 200 and r.json()["ok"] is False and "cancel_order" in r.json()["error"]
    r = await client.post(f"/api/tools/mcp-tools/{tool['id']}/test", headers=owner, json={"arguments": {}})
    assert r.status_code == 422  # checked against the schema before the server is called


async def test_the_credential_is_sent_to_the_server_but_never_returned(client, owner, mcp_server, secret_key):
    server = await _connect(client, owner, auth_type="bearer", credential="s3cret-token")
    assert server["has_credential"] is True
    detail = await client.get(f"/api/tools/mcp-servers/{server['id']}", headers=owner)
    assert "s3cret-token" not in detail.text and "credential" not in detail.json()
    assert (await client.post(f"/api/tools/mcp-servers/{server['id']}/test", headers=owner)).json()["ok"]
    assert "Bearer s3cret-token" in mcp_server.auth


async def test_a_credential_needs_the_encryption_key(client, owner, mcp_server, monkeypatch):
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", None)
    r = await client.post(
        "/api/tools/mcp-servers",
        headers=owner,
        json={"name": "Orders", "url": URL, "auth_type": "bearer", "credential": "s3cret"},
    )
    assert r.status_code == 422 and "SECRETS_ENCRYPTION_KEY" in r.json()["detail"]


@pytest.mark.parametrize("url", ["https://10.0.0.1/mcp", "http://mcp.example.com/mcp", "https://169.254.169.254/"])
async def test_a_private_or_plain_http_endpoint_is_refused(client, owner, url):
    r = await client.post("/api/tools/mcp-servers", headers=owner, json={"name": "Inside", "url": url})
    assert r.status_code == 422


async def test_an_unreachable_server_is_reported(client, owner, monkeypatch):
    def refuse(request):
        raise httpx2.ConnectError("refused", request=request)

    monkeypatch.setattr(outbound, "mcp_transport", lambda: httpx2.MockTransport(refuse))
    server = await _connect(client, owner)
    test = (await client.post(f"/api/tools/mcp-servers/{server['id']}/test", headers=owner)).json()
    assert test["ok"] is False and "reach" in test["error"]
    assert (await client.post(f"/api/tools/mcp-servers/{server['id']}/discover", headers=owner)).status_code == 502
    (listed,) = (await client.get("/api/tools/mcp-servers", headers=owner)).json()
    assert listed["last_error"]


async def test_deleting_a_server_removes_its_tools_and_their_access_rules(client, owner, mcp_server):
    server = await _connect(client, owner)
    await _import(client, owner, server, publish=True)
    r = await client.put(f"/api/ai/tools/{GET_ORDER}/access", headers=owner, json={"restricted": True})
    assert r.status_code == 200
    assert (await client.delete(f"/api/tools/mcp-servers/{server['id']}", headers=owner)).status_code == 204
    names = {t["name"] for t in (await client.get("/api/ai/tools", headers=owner)).json()}
    assert GET_ORDER not in names
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        assert await db.scalar(select(AiToolRule).where(AiToolRule.tool_name == GET_ORDER)) is None


async def test_another_workspace_cannot_see_or_change_servers_and_tools(client, owner, mcp_server):
    server = await _connect(client, owner)
    (tool,) = await _import(client, owner, server)
    other = await _second_workspace(client)
    assert (await client.get("/api/tools/mcp-servers", headers=other)).json() == []
    assert (await client.get(f"/api/tools/mcp-servers/{server['id']}", headers=other)).status_code == 404
    assert (
        await client.patch(f"/api/tools/mcp-servers/{server['id']}", headers=other, json={"name": "Mine"})
    ).status_code == 404
    assert (
        await client.patch(f"/api/tools/mcp-tools/{tool['id']}", headers=other, json={"published": True})
    ).status_code == 404
    assert (await client.delete(f"/api/tools/mcp-servers/{server['id']}", headers=other)).status_code == 404


async def test_reading_needs_tools_read_and_changing_needs_tools_manage(client, owner, teammate):
    agent = await teammate()
    assert (await client.get("/api/tools/mcp-servers", headers=headers_of(agent))).status_code == 403
    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Tool viewer", "permissions": ["tools.read"]})
    ).json()["id"]
    await client.put(f"/api/roles/members/{agent['user_id']}", headers=owner, json={"role_ids": [role]})
    assert (await client.get("/api/tools/mcp-servers", headers=headers_of(agent))).status_code == 200
    r = await client.post("/api/tools/mcp-servers", headers=headers_of(agent), json={"name": "X", "url": URL})
    assert r.status_code == 403


def test_tool_names_fit_access_rules_and_stay_unique():
    from app.features.ai.tools import TOOLS
    from app.features.mcp_connectors.service import NAME_MAX, tool_name

    taken: set[str] = set()
    long_name = "search_every_customer_order_in_the_warehouse_system"
    first = tool_name("warehouse", long_name, taken)
    taken.add(first)
    second = tool_name("warehouse", long_name, taken)
    assert len(first) <= NAME_MAX and len(second) <= NAME_MAX and first != second
    assert tool_name("search", "knowledge base", set()) not in TOOLS  # "search_knowledge_base" is built in
