from core import api


def list_subagents() -> list[dict]:
    return api.get("/subagents")


def get_subagent(subagent_id: str) -> dict:
    return api.get(f"/subagents/{subagent_id}")


def create_subagent(body: dict) -> dict:
    return api.post("/subagents", json=body)


def update_subagent(subagent_id: str, changes: dict) -> dict:
    return api.patch(f"/subagents/{subagent_id}", json=changes)


def delete_subagent(subagent_id: str) -> None:
    return api.delete(f"/subagents/{subagent_id}")


def tool_catalog() -> list[dict]:
    """Every tool a subagent can use, with the subagent that already has it."""
    return api.get("/subagents/tool-catalog")


def preview_subagent(subagent_id: str, arguments: dict) -> dict:
    return api.post(f"/subagents/{subagent_id}/preview", json={"arguments": arguments})


def ai_settings() -> dict:
    """The workspace's AI settings, for the providers this server offers (open to every member)."""
    return api.get("/ai/settings")
