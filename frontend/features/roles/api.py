from core import api


def list_permissions() -> list[dict]:
    return api.get("/roles/permissions")


def list_roles() -> list[dict]:
    return api.get("/roles")


def create_role(name: str, description: str, permissions: list[str]) -> dict:
    return api.post("/roles", json={"name": name, "description": description, "permissions": permissions})


def update_role(role_id: str, **changes) -> dict:
    return api.patch(f"/roles/{role_id}", json=changes)


def delete_role(role_id: str) -> None:
    api.delete(f"/roles/{role_id}")


def get_agent_defaults() -> dict:
    return api.get("/roles/base/agent")


def set_agent_defaults(permissions: list[str] | None = None, reset: bool = False) -> dict:
    return api.put("/roles/base/agent", json={"permissions": permissions or [], "reset": reset})


def list_members() -> list[dict]:
    return api.get("/roles/members")


def set_member_roles(user_id: str, role_ids: list[str]) -> dict:
    return api.put(f"/roles/members/{user_id}", json={"role_ids": role_ids})
