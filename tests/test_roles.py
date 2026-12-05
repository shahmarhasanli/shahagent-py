"""Permissions and custom roles."""

from app.features.roles.service import PERMISSIONS
from tests.conftest import headers_of


async def test_owner_and_admin_hold_every_permission(client, owner, teammate):
    admin = headers_of(await teammate("admin", role="admin"))
    for headers in (owner, admin):
        r = await client.get("/api/roles/permissions", headers=headers)
        assert r.status_code == 200
        assert {p["code"] for p in r.json()} == set(PERMISSIONS)
        doc = await client.post(
            "/api/knowledge/documents/text", headers=headers, json={"title": "Prices", "content": "40 AZN."}
        )
        assert doc.status_code == 202


async def test_agent_cannot_change_knowledge(client, owner, teammate):
    agent = headers_of(await teammate())
    r = await client.post(
        "/api/knowledge/documents/text", headers=agent, json={"title": "Prices", "content": "40 AZN."}
    )
    assert r.status_code == 403
    assert "knowledge.manage" in r.json()["detail"]
    assert (await client.get("/api/knowledge/documents", headers=agent)).status_code == 200
