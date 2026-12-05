"""Permissions and custom roles."""

from app.features.roles.service import PERMISSIONS
from tests.conftest import headers_of
from tests.test_hardening import _second_workspace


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


# ---------- custom roles ----------


async def _role(client, headers, name="Knowledge editor", permissions=("knowledge.manage",)) -> dict:
    r = await client.post("/api/roles", headers=headers, json={"name": name, "permissions": list(permissions)})
    assert r.status_code == 201, r.text
    return r.json()


async def _assign(client, headers, user_id, *role_ids) -> int:
    r = await client.put(f"/api/roles/members/{user_id}", headers=headers, json={"role_ids": list(role_ids)})
    return r.status_code


async def _can_add_knowledge(client, headers) -> bool:
    r = await client.post("/api/knowledge/documents/text", headers=headers, json={"title": "T", "content": "x"})
    assert r.status_code in (202, 403), r.text
    return r.status_code == 202


async def test_a_custom_role_gives_its_permissions_to_its_members(client, owner, teammate):
    agent = await teammate()
    role = await _role(client, owner)
    assert not await _can_add_knowledge(client, headers_of(agent))

    assert await _assign(client, owner, agent["user_id"], role["id"]) == 200
    assert await _can_add_knowledge(client, headers_of(agent))
    members = {m["user_id"]: m for m in (await client.get("/api/roles/members", headers=owner)).json()}
    assert members[agent["user_id"]]["role_ids"] == [role["id"]]

    assert await _assign(client, owner, agent["user_id"]) == 200  # removed again
    assert not await _can_add_knowledge(client, headers_of(agent))


async def test_turning_a_role_off_or_deleting_it_takes_its_permissions_away(client, owner, teammate):
    agent = await teammate()
    role = await _role(client, owner)
    await _assign(client, owner, agent["user_id"], role["id"])

    r = await client.patch(f"/api/roles/{role['id']}", headers=owner, json={"is_active": False})
    assert r.status_code == 200
    assert not await _can_add_knowledge(client, headers_of(agent))
    await client.patch(f"/api/roles/{role['id']}", headers=owner, json={"is_active": True})
    assert await _can_add_knowledge(client, headers_of(agent))

    assert (await client.delete(f"/api/roles/{role['id']}", headers=owner)).status_code == 204
    assert not await _can_add_knowledge(client, headers_of(agent))
    assert (await client.get("/api/roles", headers=owner)).json() == []


async def test_a_role_cannot_carry_owner_only_or_unknown_permissions(client, owner):
    for codes in (["roles.manage"], ["nope.do"]):
        r = await client.post("/api/roles", headers=owner, json={"name": "X", "permissions": codes})
        assert r.status_code == 422
    role = await _role(client, owner)
    r = await client.patch(f"/api/roles/{role['id']}", headers=owner, json={"permissions": ["roles.manage"]})
    assert r.status_code == 422


async def test_role_names_are_unique_in_a_workspace(client, owner):
    await _role(client, owner, name="Vet")
    r = await client.post("/api/roles", headers=owner, json={"name": "Vet"})
    assert r.status_code == 409


async def test_agents_cannot_manage_roles(client, owner, teammate):
    agent = headers_of(await teammate())
    assert (await client.post("/api/roles", headers=agent, json={"name": "Me"})).status_code == 403
    assert (await client.get("/api/roles", headers=agent)).status_code == 200


async def test_roles_and_members_of_another_workspace_are_rejected(client, owner, teammate):
    agent = await teammate()
    role = await _role(client, owner)
    other = await _second_workspace(client)
    other_role = await _role(client, other, name="Theirs")

    assert await _assign(client, owner, agent["user_id"], other_role["id"]) == 404
    assert await _assign(client, other, agent["user_id"], other_role["id"]) == 404  # not their member
    assert (await client.patch(f"/api/roles/{role['id']}", headers=other, json={"name": "Hacked"})).status_code == 404
    assert (await client.get("/api/roles", headers=other)).json()[0]["name"] == "Theirs"
