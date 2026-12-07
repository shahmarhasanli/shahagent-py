from core import api


def list_tools() -> list[dict]:
    """Every AI tool (built-in and the workspace's own) with its access rule (ai.manage)."""
    return api.get("/ai/tools")


def set_tool_access(name: str, restricted: bool, role_ids: list[str], user_ids: list[str]) -> dict:
    body = {
        "restricted": restricted,
        "role_ids": role_ids if restricted else [],
        "user_ids": user_ids if restricted else [],
    }
    return api.put(f"/ai/tools/{name}/access", json=body)


def access_subjects() -> dict:
    """Custom roles and members to choose from (the roles endpoints are open to every member)."""
    return {"roles": api.get("/roles"), "members": api.get("/roles/members")}


# ---------- MCP servers (app/features/mcp_connectors) ----------


def list_mcp_servers() -> list[dict]:
    return api.get("/tools/mcp-servers")


def get_mcp_server(server_id: str) -> dict:
    return api.get(f"/tools/mcp-servers/{server_id}")


def create_mcp_server(body: dict) -> dict:
    return api.post("/tools/mcp-servers", json=body)


def update_mcp_server(server_id: str, changes: dict) -> dict:
    return api.patch(f"/tools/mcp-servers/{server_id}", json=changes)


def delete_mcp_server(server_id: str) -> None:
    return api.delete(f"/tools/mcp-servers/{server_id}")


def test_mcp_server(server_id: str) -> dict:
    return api.post(f"/tools/mcp-servers/{server_id}/test")


def discover_mcp_tools(server_id: str) -> dict:
    return api.post(f"/tools/mcp-servers/{server_id}/discover")


def import_mcp_tools(server_id: str, names: list[str], publish: bool, use_cases: list[str]) -> list[dict]:
    body = {"names": names, "publish": publish, "use_cases": use_cases}
    return api.post(f"/tools/mcp-servers/{server_id}/import", json=body)


def update_mcp_tool(tool_id: str, changes: dict) -> dict:
    return api.patch(f"/tools/mcp-tools/{tool_id}", json=changes)


def delete_mcp_tool(tool_id: str) -> None:
    return api.delete(f"/tools/mcp-tools/{tool_id}")


def test_mcp_tool(tool_id: str, arguments: dict) -> dict:
    return api.post(f"/tools/mcp-tools/{tool_id}/test", json={"arguments": arguments})


def list_mcp_catalog() -> list[dict]:
    return api.get("/tools/mcp-catalog")


def connect_mcp_catalog(provider_id: str, body: dict) -> dict:
    """body: {"fields", "access_token", "oauth_client_id", "oauth_client_secret"}; the answer says
    what happened or what's needed (an authorize URL, a token or an OAuth client)."""
    return api.post(f"/tools/mcp-catalog/{provider_id}/connect", json=body)


def start_mcp_oauth(server_id: str, body: dict | None = None) -> dict:
    """body: optional {"client_id", "client_secret"}; same answer as connect_mcp_catalog."""
    return api.post(f"/tools/mcp-servers/{server_id}/oauth/start", json=body or {})


# ---------- API tools (app/features/api_tools) ----------


def list_api_connections() -> list[dict]:
    return api.get("/tools/api-connections")


def get_api_connection(connection_id: str) -> dict:
    return api.get(f"/tools/api-connections/{connection_id}")


def create_api_connection(body: dict) -> dict:
    return api.post("/tools/api-connections", json=body)


def update_api_connection(connection_id: str, changes: dict) -> dict:
    return api.patch(f"/tools/api-connections/{connection_id}", json=changes)


def delete_api_connection(connection_id: str) -> None:
    return api.delete(f"/tools/api-connections/{connection_id}")


def test_api_connection(connection_id: str, path: str = "") -> dict:
    return api.post(f"/tools/api-connections/{connection_id}/test", json={"path": path})


def create_api_tool(body: dict) -> dict:
    return api.post("/tools/api-tools", json=body)


def update_api_tool(tool_id: str, changes: dict) -> dict:
    return api.patch(f"/tools/api-tools/{tool_id}", json=changes)


def delete_api_tool(tool_id: str) -> None:
    return api.delete(f"/tools/api-tools/{tool_id}")


def test_api_tool(tool_id: str, arguments: dict) -> dict:
    return api.post(f"/tools/api-tools/{tool_id}/test", json={"arguments": arguments})


def preview_openapi(connection_id: str, source: dict) -> dict:
    """source: {"spec": text} or {"url": ...}."""
    return api.post(f"/tools/api-connections/{connection_id}/openapi/preview", json=source)


def import_openapi(
    connection_id: str, source: dict, keys: list[str], publish: bool, use_cases: list[str]
) -> list[dict]:
    body = {**source, "keys": keys, "publish": publish, "use_cases": use_cases}
    return api.post(f"/tools/api-connections/{connection_id}/openapi/import", json=body)
