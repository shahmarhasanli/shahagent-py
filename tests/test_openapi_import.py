"""Importing API tools from an OpenAPI 3 spec: preview the operations, import chosen ones, and call
them. The API and the spec URL are an httpx mock transport, so nothing leaves the test process."""

import json

import httpx
import pytest

from app.core import outbound
from tests.test_hardening import _second_workspace

BASE = "https://api.example.com/v1"

SPEC = """
openapi: 3.0.3
info: {title: Shop API, version: "2.1"}
servers: [{url: "https://api.example.com/v1"}]
paths:
  /orders/{order_id}:
    parameters:
      - $ref: "#/components/parameters/OrderId"
    get:
      operationId: getOrder
      summary: Get an order
      description: Returns one order with its status.
      parameters:
        - {name: expand, in: query, schema: {type: string, enum: [items, customer]}}
        - {name: Authorization, in: header, required: true, schema: {type: string}}
        - {name: session, in: cookie, schema: {type: string}}
    patch:
      operationId: updateOrder
      summary: Change an order
      requestBody:
        required: true
        content:
          application/json:
            schema:
              allOf:
                - $ref: "#/components/schemas/OrderChange"
                - {type: object, properties: {notify: {type: boolean}}}
  /orders:
    get:
      summary: List orders
      parameters:
        - {name: status, in: query, schema: {$ref: "#/components/schemas/Status"}}
        - {name: limit, in: query, schema: {type: integer}}
  /uploads:
    post:
      operationId: uploadFile
      requestBody:
        required: true
        content:
          multipart/form-data:
            schema: {type: object}
  /tree:
    get:
      operationId: getTree
      parameters:
        - {name: node, in: query, schema: {$ref: "#/components/schemas/Node"}}
components:
  parameters:
    OrderId: {name: order_id, in: path, required: true, description: The order's id, schema: {type: string}}
  schemas:
    Status: {type: string, enum: [open, shipped]}
    OrderChange:
      type: object
      required: [note]
      properties:
        note: {type: string, description: What changed}
        status: {$ref: "#/components/schemas/Status"}
    Node:
      type: object
      properties:
        child: {$ref: "#/components/schemas/Node"}
"""


class _Api:
    def __init__(self):
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/openapi.yaml":
            return httpx.Response(200, text=SPEC)
        return httpx.Response(200, json={"ok": True})


@pytest.fixture(autouse=True)  # no test here may reach the network
def mock_api(monkeypatch) -> _Api:
    api = _Api()
    monkeypatch.setattr(outbound, "http_transport", lambda: httpx.MockTransport(api))
    return api


async def _connect(client, headers) -> dict:
    r = await client.post(
        "/api/tools/api-connections", headers=headers, json={"name": "Shop", "slug": "shop", "base_url": BASE}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _preview(client, headers, conn, **source) -> dict:
    r = await client.post(
        f"/api/tools/api-connections/{conn['id']}/openapi/preview", headers=headers, json=source or {"spec": SPEC}
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _import(client, headers, conn, keys, **body):
    return await client.post(
        f"/api/tools/api-connections/{conn['id']}/openapi/import",
        headers=headers,
        json={"spec": SPEC, "keys": keys, **body},
    )


async def test_the_preview_lists_each_operation_as_the_tool_it_would_become(client, owner):
    conn = await _connect(client, owner)
    preview = await _preview(client, owner, conn)
    assert (preview["title"], preview["version"], preview["servers"]) == ("Shop API", "2.1", [BASE])
    ops = {op["key"]: op for op in preview["operations"]}
    assert set(ops) == {
        "GET /orders/{order_id}",
        "PATCH /orders/{order_id}",
        "GET /orders",
        "POST /uploads",
        "GET /tree",
    }

    get_order = ops["GET /orders/{order_id}"]
    assert get_order["name"] == "shop_get_order" and get_order["read_only"] and get_order["problem"] is None
    params = {p["name"]: p for p in get_order["parameters"]}
    assert set(params) == {"order_id", "expand"}  # Authorization comes from the connection; the cookie is optional
    assert params["order_id"]["location"] == "path" and params["order_id"]["description"] == "The order's id"
    assert params["expand"]["enum"] == ["items", "customer"]

    update = {p["name"]: p for p in ops["PATCH /orders/{order_id}"]["parameters"]}
    assert {n: (p["location"], p["required"]) for n, p in update.items()} == {
        "order_id": ("path", True),
        "note": ("body", True),
        "status": ("body", False),
        "notify": ("body", False),
    }
    assert update["status"]["enum"] == ["open", "shipped"] and update["notify"]["type"] == "boolean"

    assert ops["GET /orders"]["name"] == "shop_get_orders"  # no operationId: method and path
    assert "isn't JSON" in ops["POST /uploads"]["problem"]
    assert ops["GET /tree"]["problem"] is None  # a recursive schema is read one level deep
    assert (await client.get(f"/api/tools/api-connections/{conn['id']}", headers=owner)).json()["tools"] == []


async def test_imported_tools_call_the_api_with_their_parameters(client, owner, mock_api):
    conn = await _connect(client, owner)
    r = await _import(client, owner, conn, ["GET /orders/{order_id}", "PATCH /orders/{order_id}"], publish=True)
    assert r.status_code == 200, r.text
    tools = {t["method"]: t for t in r.json()}
    assert tools["GET"]["published"] and tools["GET"]["use_cases"] == ["staff"]
    assert tools["GET"]["description"] == "Get an order\n\nReturns one order with its status."
    assert tools["PATCH"]["read_only"] is False

    args = {"order_id": "A-1", "note": "Gift wrap", "status": None, "notify": True}
    r = await client.post(f"/api/tools/api-tools/{tools['PATCH']['id']}/test", headers=owner, json={"arguments": args})
    assert r.json()["ok"] is True
    sent = mock_api.requests[-1]
    assert sent.method == "PATCH" and str(sent.url) == f"{BASE}/orders/A-1"
    assert json.loads(sent.content) == {"note": "Gift wrap", "notify": True}

    again = await _preview(client, owner, conn)
    exists = {op["key"]: op["exists"] for op in again["operations"]}
    assert exists["GET /orders/{order_id}"] and not exists["GET /orders"]


async def test_an_operation_that_cant_work_or_isnt_in_the_spec_is_refused(client, owner):
    conn = await _connect(client, owner)
    assert (await _import(client, owner, conn, ["POST /uploads"])).status_code == 422
    assert (await _import(client, owner, conn, ["GET /nowhere"])).status_code == 422
    assert (await client.get(f"/api/tools/api-connections/{conn['id']}", headers=owner)).json()["tools"] == []


async def test_a_spec_is_read_from_its_url(client, owner, mock_api):
    conn = await _connect(client, owner)
    preview = await _preview(client, owner, conn, url="https://api.example.com/openapi.yaml")
    assert len(preview["operations"]) == 5
    assert str(mock_api.requests[-1].url) == "https://api.example.com/openapi.yaml"


@pytest.mark.parametrize("url", ["https://10.0.0.1/openapi.json", "http://api.example.com/openapi.json"])
async def test_a_spec_url_on_a_private_or_plain_http_address_is_refused(client, owner, url):
    conn = await _connect(client, owner)
    r = await client.post(f"/api/tools/api-connections/{conn['id']}/openapi/preview", headers=owner, json={"url": url})
    assert r.status_code == 422


@pytest.mark.parametrize(
    "spec",
    [
        "not: [valid",  # broken YAML
        '{"swagger": "2.0", "paths": {"/a": {}}}',  # Swagger 2
        '{"openapi": "3.0.0", "paths": {}}',  # no paths
        '{"openapi": "3.0.0", "paths": {"/a": {"head": {}}}}',  # no operation to import
        "x" * 2_000_001,  # too large
    ],
)
async def test_a_spec_that_cant_be_read_is_refused(client, owner, spec):
    conn = await _connect(client, owner)
    r = await client.post(
        f"/api/tools/api-connections/{conn['id']}/openapi/preview", headers=owner, json={"spec": spec}
    )
    assert r.status_code == 422


async def test_another_workspace_cannot_import_into_a_connection(client, owner):
    conn = await _connect(client, owner)
    other = await _second_workspace(client)
    r = await client.post(
        f"/api/tools/api-connections/{conn['id']}/openapi/preview", headers=other, json={"spec": SPEC}
    )
    assert r.status_code == 404
    assert (await _import(client, other, conn, ["GET /orders"])).status_code == 404
