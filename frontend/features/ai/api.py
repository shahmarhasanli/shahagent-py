from core import api


def get_usage() -> dict:
    return api.get("/ai/usage")


def get_settings() -> dict:
    return api.get("/ai/settings")


def update_settings(changes: dict) -> dict:
    return api.patch("/ai/settings", json=changes)
