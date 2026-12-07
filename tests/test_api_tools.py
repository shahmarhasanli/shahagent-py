"""API tools: connect a REST API, define HTTP tools on it, test and publish them for the AI. The API
is an httpx mock transport, so nothing leaves the test process."""

import json

import httpx
import pytest
from cryptography.fernet import Fernet

from app.config import get_settings
from app.core import outbound
from tests.conftest import headers_of, response, text_block, tool_block
from tests.test_agent_tools import _results
from tests.test_ai_drafts import _conversation, _draft, _offered
from tests.test_hardening import _second_workspace

BASE = "https://api.example.com/v1"
GET_ORDER = "shop_get_order"


class _Api:
    """A small orders API that records every request it gets."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.status = 200  # forced status for every answer when not 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="nope")
        if request.url.path.startswith("/v1/orders/"):
            order_id = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"id": order_id, "status": "shipped"})
        return httpx.Response(200, json={"ok": True})

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]


@pytest.fixture(autouse=True)  # no test here may reach the network
def mock_api(monkeypatch) -> _Api:
    api = _Api()
    monkeypatch.setattr(outbound, "http_transport", lambda: httpx.MockTransport(api))
    return api


@pytest.fixture
def secret_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", Fernet.generate_key().decode())


async def _connect(client, headers, **extra) -> dict:
    body = {"name": "Shop", "slug": "shop", "base_url": BASE, **extra}
    r = await client.post("/api/tools/api-connections", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _get_order_tool(client, headers, connection, **extra) -> dict:
    body = {
        "connection_id": connection["id"],
        "display_name": "Get order",
        "name": "get_order",
        "description": "Look up an order by its id.",
        "path": "/orders/{order_id}",
        "parameters": [{"name": "order_id", "location": "path", "required": True}],
        **extra,
    }
    r = await client.post("/api/tools/api-tools", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def test_a_tool_puts_each_argument_where_its_parameter_says(client, owner, mock_api):
    conn = await _connect(client, owner, default_headers={"Accept": "application/json", "X-Version": "1"})
    r = await client.post(
        "/api/tools/api-tools",
        headers=owner,
        json={
            "connection_id": conn["id"],
            "display_name": "Add note",
            "method": "POST",
            "path": "/customers/{customer_id}/notes",
            "parameters": [
                {"name": "customer_id", "location": "path", "required": True},
                {"name": "notify", "location": "query", "type": "boolean"},
                {"name": "X-Version", "location": "header"},
                {"name": "text", "location": "body", "required": True},
                {"name": "pinned", "location": "body", "type": "boolean"},
            ],
        },
    )
    assert r.status_code == 201, r.text
    tool = r.json()
    assert tool["name"] == "shop_add_note" and tool["read_only"] is False and tool["strict"] is True
    assert tool["published"] is False and tool["use_cases"] == ["staff"]
    assert tool["input_schema"]["properties"]["notify"]["type"] == ["boolean", "null"]

    args = {"customer_id": "a/b ?", "notify": True, "X-Version": "2", "text": "Called back", "pinned": None}
    test = (
        await client.post(f"/api/tools/api-tools/{tool['id']}/test", headers=owner, json={"arguments": args})
    ).json()
    assert test["ok"] is True and test["status"] == 200
    sent = mock_api.last
    assert sent.method == "POST"
    assert sent.url.raw_path.decode() == "/v1/customers/a%2Fb%20%3F/notes?notify=true"  # one encoded segment
    assert sent.headers["X-Version"] == "2" and sent.headers["Accept"] == "application/json"
    assert json.loads(sent.content) == {"text": "Called back"}  # a null optional value is left out


async def test_a_published_tool_is_called_by_the_ai_in_a_draft(client, owner, fake_claude, mock_api):
    conn = await _connect(client, owner)
    tool = await _get_order_tool(client, owner, conn)
    _, conv = await _conversation(client, owner)

    fake = fake_claude(response([text_block("Draft")]))
    assert (await _draft(client, owner, conv)).status_code == 200
    assert GET_ORDER not in _offered(fake.calls[0])  # not published yet

    await client.patch(f"/api/tools/api-tools/{tool['id']}", headers=owner, json={"published": True})
    fake = fake_claude(
        response([tool_block("t1", GET_ORDER, {"order_id": "A-1"})], stop_reason="tool_use"),
        response([text_block("Your order A-1 has shipped.")]),
    )
    assert (await _draft(client, owner, conv)).status_code == 200
    ((result, is_error),) = _results(fake.calls[1])
    assert not is_error and result == {"id": "A-1", "status": "shipped"}
    assert str(mock_api.last.url) == f"{BASE}/orders/A-1"


async def test_refused_credentials_reach_the_ai_as_a_permission_error(client, owner, fake_claude, mock_api):
    conn = await _connect(client, owner)
    await _get_order_tool(client, owner, conn, published=True)
    _, conv = await _conversation(client, owner)
    mock_api.status = 401
    fake = fake_claude(
        response([tool_block("t1", GET_ORDER, {"order_id": "A-1"})], stop_reason="tool_use"),
        response([text_block("I can't check that right now.")]),
    )
    assert (await _draft(client, owner, conv)).status_code == 200
    ((result, is_error),) = _results(fake.calls[1])
    assert is_error and result["error_category"] == "permission" and not result["is_retryable"]


@pytest.mark.parametrize(("status", "retryable"), [(404, False), (503, True), (429, True)])
async def test_an_error_status_is_a_failed_test(client, owner, mock_api, status, retryable):
    conn = await _connect(client, owner)
    tool = await _get_order_tool(client, owner, conn)
    mock_api.status = status
    test = (
        await client.post(
            f"/api/tools/api-tools/{tool['id']}/test", headers=owner, json={"arguments": {"order_id": "1"}}
        )
    ).json()
    assert test["ok"] is False and test["status"] == status and f"HTTP {status}" in test["error"]
    assert test["request"] == f"GET {BASE}/orders/1"


async def test_arguments_that_dont_fit_the_schema_are_refused_before_the_call(client, owner, mock_api):
    conn = await _connect(client, owner)
    tool = await _get_order_tool(client, owner, conn)
    for args in ({}, {"order_id": ".."}):
        r = await client.post(f"/api/tools/api-tools/{tool['id']}/test", headers=owner, json={"arguments": args})
        assert r.status_code == 422
    assert mock_api.requests == []


@pytest.mark.parametrize(
    ("method", "path", "parameters"),
    [
        ("GET", "/orders/{order_id}", []),  # a path variable without a parameter
        ("GET", "/orders", [{"name": "order_id", "location": "path"}]),  # a path parameter not in the path
        ("GET", "/orders", [{"name": "note", "location": "body"}]),  # a body on GET
        ("POST", "/orders", [{"name": "Authorization", "location": "header"}]),  # overriding auth
        ("GET", "/orders", [{"name": "q", "location": "query"}, {"name": "q", "location": "query"}]),
        ("GET", "orders", []),  # no leading /
    ],
)
async def test_a_definition_that_cant_work_is_refused(client, owner, method, path, parameters):
    conn = await _connect(client, owner)
    r = await client.post(
        "/api/tools/api-tools",
        headers=owner,
        json={
            "connection_id": conn["id"],
            "display_name": "X",
            "method": method,
            "path": path,
            "parameters": parameters,
        },
    )
    assert r.status_code == 422


async def test_the_credential_is_sent_but_never_returned(client, owner, mock_api, secret_key):
    conn = await _connect(client, owner, auth_type="api_key", auth_header_name="X-Api-Key", credential="s3cret")
    assert conn["has_credential"] is True
    detail = await client.get(f"/api/tools/api-connections/{conn['id']}", headers=owner)
    assert "s3cret" not in detail.text and "credential" not in detail.json()
    test = (
        await client.post(f"/api/tools/api-connections/{conn['id']}/test", headers=owner, json={"path": "/health"})
    ).json()
    assert test["ok"] is True and test["status"] == 200
    assert mock_api.last.headers["X-Api-Key"] == "s3cret" and str(mock_api.last.url) == f"{BASE}/health"

    r = await client.patch(
        f"/api/tools/api-connections/{conn['id']}", headers=owner, json={"auth_type": "none", "clear_credential": True}
    )
    assert r.json()["has_credential"] is False


@pytest.mark.parametrize("url", ["https://10.0.0.1/v1", "http://api.example.com/v1", "https://169.254.169.254/"])
async def test_a_private_or_plain_http_base_url_is_refused(client, owner, url):
    r = await client.post("/api/tools/api-connections", headers=owner, json={"name": "Inside", "base_url": url})
    assert r.status_code == 422


async def test_deleting_a_connection_removes_its_tools_from_the_ai(client, owner, mock_api):
    conn = await _connect(client, owner)
    await _get_order_tool(client, owner, conn, published=True)
    names = {t["name"] for t in (await client.get("/api/ai/tools", headers=owner)).json()}
    assert GET_ORDER in names
    assert (await client.delete(f"/api/tools/api-connections/{conn['id']}", headers=owner)).status_code == 204
    names = {t["name"] for t in (await client.get("/api/ai/tools", headers=owner)).json()}
    assert GET_ORDER not in names


async def test_tool_names_stay_unique_in_the_workspace(client, owner):
    conn = await _connect(client, owner)
    first = await _get_order_tool(client, owner, conn)
    second = await _get_order_tool(client, owner, conn)
    assert first["name"] == GET_ORDER and second["name"] != GET_ORDER


async def test_another_workspace_cannot_see_or_change_connections_and_tools(client, owner):
    conn = await _connect(client, owner)
    tool = await _get_order_tool(client, owner, conn)
    other = await _second_workspace(client)
    assert (await client.get("/api/tools/api-connections", headers=other)).json() == []
    assert (await client.get(f"/api/tools/api-connections/{conn['id']}", headers=other)).status_code == 404
    r = await client.patch(f"/api/tools/api-tools/{tool['id']}", headers=other, json={"published": True})
    assert r.status_code == 404
    r = await client.post(
        "/api/tools/api-tools", headers=other, json={"connection_id": conn["id"], "display_name": "X", "path": "/x"}
    )
    assert r.status_code == 404
    assert (await client.delete(f"/api/tools/api-connections/{conn['id']}", headers=other)).status_code == 404


async def test_reading_needs_tools_read_and_changing_needs_tools_manage(client, owner, teammate):
    agent = await teammate()
    assert (await client.get("/api/tools/api-connections", headers=headers_of(agent))).status_code == 403
    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Tool viewer", "permissions": ["tools.read"]})
    ).json()["id"]
    await client.put(f"/api/roles/members/{agent['user_id']}", headers=owner, json={"role_ids": [role]})
    assert (await client.get("/api/tools/api-connections", headers=headers_of(agent))).status_code == 200
    r = await client.post("/api/tools/api-connections", headers=headers_of(agent), json={"name": "X", "base_url": BASE})
    assert r.status_code == 403
