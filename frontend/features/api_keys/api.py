from core import api


def public_api_url() -> str:
    """Where outside systems call the public API, for the examples on the page."""
    return f"{api.API_URL}/api/v1"


def list_keys() -> list[dict]:
    return api.get("/api-keys")


def get_key(key_id: str) -> dict:
    return api.get(f"/api-keys/{key_id}")


def create_key(body: dict) -> dict:
    """The answer carries the key itself, this once only."""
    return api.post("/api-keys", json=body)


def update_key(key_id: str, changes: dict) -> dict:
    return api.patch(f"/api-keys/{key_id}", json=changes)


def revoke_key(key_id: str) -> dict:
    return api.post(f"/api-keys/{key_id}/revoke")


def delete_key(key_id: str) -> None:
    return api.delete(f"/api-keys/{key_id}")


def rotate_webhook_secret(key_id: str) -> dict:
    return api.post(f"/api-keys/{key_id}/webhook/rotate-secret")


def test_webhook(key_id: str) -> dict:
    return api.post(f"/api-keys/{key_id}/webhook/test")


def list_deliveries(key_id: str) -> list[dict]:
    return api.get(f"/api-keys/{key_id}/webhook/deliveries")


def retry_delivery(delivery_id: str) -> dict:
    return api.post(f"/api-keys/deliveries/{delivery_id}/retry")


def list_workflows() -> list[dict]:
    """The workspace's workflows, to choose a key's scope from."""
    return api.get("/workflows")


def key_runs(key_id: str) -> list[dict]:
    """Recent workflow runs this key started."""
    return api.get("/workflows/runs", params={"api_key_id": key_id})
