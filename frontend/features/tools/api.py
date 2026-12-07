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
