"""Workspace API keys: made by staff with api_keys.manage, shown once, stored hashed, capped at the
creator's permissions, and accepted only by the public API (/api/v1)."""

from datetime import timedelta

from sqlalchemy import select, update

from app.config import get_settings
from app.core.tenancy import tenant_session
from app.db import utcnow
from app.features.api_keys import service
from app.features.api_keys.models import ApiKey
from tests.conftest import headers_of
from tests.test_hardening import _second_workspace


async def _key(client, headers, **extra) -> dict:
    body = {"name": "CRM", "all_workflows": True, **extra}
    r = await client.post("/api/api-keys", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def bearer(key: dict) -> dict:
    return {"Authorization": f"Bearer {key['key']}"}


async def test_a_key_is_shown_once_and_stored_only_as_a_hash(client, owner):
    key = await _key(client, owner, permissions=["knowledge.read"])
    assert key["key"].startswith("sa_") and len(key["key"]) == 43
    assert key["key"].startswith(key["prefix"]) and key["status"] == "active"
    listed = (await client.get("/api/api-keys", headers=owner)).json()
    assert [k["id"] for k in listed] == [key["id"]] and "key" not in listed[0]
    assert "key" not in (await client.get(f"/api/api-keys/{key['id']}", headers=owner)).json()
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        stored = await db.scalar(select(ApiKey))
    assert stored.key_hash == service.hash_key(key["key"]) and key["key"] not in str(vars(stored))


async def test_a_key_authenticates_on_the_public_api_only(client, owner):
    key = await _key(client, owner)
    assert (await client.get("/api/v1/workflows", headers=bearer(key))).status_code == 200
    staff_call = {**bearer(key), "X-Tenant-Id": owner["X-Tenant-Id"]}
    assert (await client.get("/api/workflows", headers=staff_call)).status_code == 401
    assert (await client.get("/api/v1/workflows", headers=owner)).status_code == 401  # a staff token
    used = (await client.get(f"/api/api-keys/{key['id']}", headers=owner)).json()
    assert used["last_used_at"] is not None


async def test_unknown_revoked_and_expired_keys_get_the_same_401(client, owner):
    assert (await client.get("/api/v1/workflows", headers={"Authorization": "Bearer sa_nope"})).status_code == 401
    assert (await client.get("/api/v1/workflows")).status_code == 401
    revoked = await _key(client, owner)
    r = await client.post(f"/api/api-keys/{revoked['id']}/revoke", headers=owner)
    assert r.json()["status"] == "revoked"
    r = await client.get("/api/v1/workflows", headers=bearer(revoked))
    assert r.status_code == 401 and r.json()["detail"] == "Invalid or missing API key"
    expiring = await _key(client, owner, expires_at=(utcnow() + timedelta(hours=1)).isoformat())
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        await db.execute(update(ApiKey).where(ApiKey.id == expiring["id"]).values(expires_at=utcnow()))
        await db.commit()
    assert (await client.get(f"/api/api-keys/{expiring['id']}", headers=owner)).json()["status"] == "expired"
    assert (await client.get("/api/v1/workflows", headers=bearer(expiring))).status_code == 401


async def test_a_key_gets_only_permissions_its_creator_holds(client, owner, teammate):
    r = await client.post("/api/api-keys", headers=owner, json={"name": "X", "permissions": ["workflows.manage"]})
    assert r.status_code == 422 and "can't be given" in r.json()["detail"]
    r = await client.post("/api/api-keys", headers=owner, json={"name": "X", "workflow_ids": ["nope"]})
    assert r.status_code == 422 and "Unknown workflows" in r.json()["detail"]
    r = await client.post(
        "/api/api-keys", headers=owner, json={"name": "X", "expires_at": (utcnow() - timedelta(days=1)).isoformat()}
    )
    assert r.status_code == 422
    key = await _key(client, owner, permissions=["contacts.read", "contacts.read"])
    assert key["permissions"] == ["contacts.read"]
    r = await client.patch(f"/api/api-keys/{key['id']}", headers=owner, json={"permissions": ["roles.manage"]})
    assert r.status_code == 422


async def test_only_owners_and_admins_manage_keys(client, owner, teammate):
    agent = headers_of(await teammate())
    assert (await client.get("/api/api-keys", headers=agent)).status_code == 403
    assert (await client.post("/api/api-keys", headers=agent, json={"name": "X"})).status_code == 403
    r = await client.post("/api/roles", headers=owner, json={"name": "Keys", "permissions": ["api_keys.manage"]})
    assert r.status_code == 422  # not assignable to a custom role
    admin = headers_of(await teammate("admin", "admin"))
    assert (await client.get("/api/api-keys", headers=admin)).status_code == 200


async def test_a_key_must_be_revoked_before_it_is_deleted(client, owner):
    key = await _key(client, owner)
    assert (await client.delete(f"/api/api-keys/{key['id']}", headers=owner)).status_code == 409
    await client.post(f"/api/api-keys/{key['id']}/revoke", headers=owner)
    r = await client.patch(f"/api/api-keys/{key['id']}", headers=owner, json={"name": "Y"})
    assert r.status_code == 409
    assert (await client.delete(f"/api/api-keys/{key['id']}", headers=owner)).status_code == 204
    assert (await client.get("/api/api-keys", headers=owner)).json() == []


async def test_keys_are_workspace_scoped(client, owner):
    key = await _key(client, owner)
    other = await _second_workspace(client)
    assert (await client.get("/api/api-keys", headers=other)).json() == []
    for method, path in [
        ("get", f"/api/api-keys/{key['id']}"),
        ("patch", f"/api/api-keys/{key['id']}"),
        ("post", f"/api/api-keys/{key['id']}/revoke"),
        ("delete", f"/api/api-keys/{key['id']}"),
    ]:
        kwargs = {"json": {"name": "Z"}} if method == "patch" else {}
        assert (await getattr(client, method)(path, headers=other, **kwargs)).status_code == 404


async def test_a_key_over_its_rate_limit_gets_429(client, owner, monkeypatch):
    key = await _key(client, owner, rate_limit_per_minute=2)
    for _ in range(2):
        assert (await client.get("/api/v1/workflows", headers=bearer(key))).status_code == 200
    r = await client.get("/api/v1/workflows", headers=bearer(key))
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    monkeypatch.setattr(get_settings(), "api_key_rate_limit_per_minute", 1)
    default = await _key(client, owner)
    assert (await client.get("/api/v1/workflows", headers=bearer(default))).status_code == 200
    assert (await client.get("/api/v1/workflows", headers=bearer(default))).status_code == 429
