"""Restricted internal documents: only the uploader, knowledge managers and the roles and members
granted access can find or open them."""

from tests.conftest import headers_of
from tests.test_hardening import _second_workspace

SECRET = "Salary bands: senior vets earn 3000 AZN."


async def _restrict(client, headers, doc_id, role_ids=(), user_ids=(), restricted=True):
    return await client.put(
        f"/api/knowledge/documents/{doc_id}/access",
        headers=headers,
        json={"restricted": restricted, "role_ids": list(role_ids), "user_ids": list(user_ids)},
    )


async def _role(client, owner, name="Veterinarian") -> str:
    r = await client.post("/api/roles", headers=owner, json={"name": name, "permissions": []})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _sees(client, headers, doc_id) -> bool:
    """Whether the member finds the document everywhere they could; asserts the views agree."""
    listed = doc_id in {d["id"] for d in (await client.get("/api/knowledge/documents", headers=headers)).json()}
    found = doc_id in {
        h["document_id"] for h in (await client.get("/api/knowledge/search?q=salary", headers=headers)).json()
    }
    opened = (await client.get(f"/api/knowledge/documents/{doc_id}/access", headers=headers)).status_code
    assert opened in (200, 404)
    assert listed == found == (opened == 200), (listed, found, opened)
    return listed


async def _secret(add_knowledge) -> str:
    return (await add_knowledge("Salaries", SECRET, visibility="internal"))["id"]


async def test_an_unrestricted_internal_document_is_open_to_all_staff(client, teammate, add_knowledge):
    doc = await _secret(add_knowledge)
    assert await _sees(client, headers_of(await teammate()), doc)


async def test_restricted_with_no_grants_leaves_it_to_the_uploader_and_admins(client, owner, teammate, add_knowledge):
    agent, admin = headers_of(await teammate()), headers_of(await teammate("admin", role="admin"))
    doc = await _secret(add_knowledge)
    r = await _restrict(client, owner, doc)
    assert r.status_code == 200, r.text
    assert r.json() == {"document_id": doc, "restricted": True, "role_ids": [], "user_ids": []}

    assert not await _sees(client, agent, doc)
    assert await _sees(client, admin, doc)
    assert await _sees(client, owner, doc)
    listed = (await client.get("/api/knowledge/documents", headers=owner)).json()
    assert next(d for d in listed if d["id"] == doc)["access_restricted"] is True


async def test_a_role_grant_opens_it_to_that_roles_members(client, owner, teammate, add_knowledge):
    vet, other = await teammate("vet"), await teammate("reception")
    role = await _role(client, owner)
    await client.put(f"/api/roles/members/{vet['user_id']}", headers=owner, json={"role_ids": [role]})
    doc = await _secret(add_knowledge)
    assert (await _restrict(client, owner, doc, role_ids=[role])).status_code == 200

    assert await _sees(client, headers_of(vet), doc)
    assert not await _sees(client, headers_of(other), doc)

    # Taking the role away revokes access at once.
    await client.put(f"/api/roles/members/{vet['user_id']}", headers=owner, json={"role_ids": []})
    assert not await _sees(client, headers_of(vet), doc)


async def test_deleting_or_deactivating_the_role_revokes_access(client, owner, teammate, add_knowledge):
    vet = await teammate("vet")
    role = await _role(client, owner)
    await client.put(f"/api/roles/members/{vet['user_id']}", headers=owner, json={"role_ids": [role]})
    doc = await _secret(add_knowledge)
    await _restrict(client, owner, doc, role_ids=[role])

    await client.patch(f"/api/roles/{role}", headers=owner, json={"is_active": False})
    assert not await _sees(client, headers_of(vet), doc)
    await client.patch(f"/api/roles/{role}", headers=owner, json={"is_active": True})
    assert await _sees(client, headers_of(vet), doc)

    assert (await client.delete(f"/api/roles/{role}", headers=owner)).status_code == 204
    assert not await _sees(client, headers_of(vet), doc)
    access = (await client.get(f"/api/knowledge/documents/{doc}/access", headers=owner)).json()
    assert access["role_ids"] == []


async def test_a_member_grant_opens_it_to_that_member_alone(client, owner, teammate, add_knowledge):
    chosen, other = await teammate("chosen"), await teammate("other")
    role = await _role(client, owner)
    doc = await _secret(add_knowledge)
    r = await _restrict(client, owner, doc, role_ids=[role], user_ids=[chosen["user_id"]])
    assert r.json()["role_ids"] == [role] and r.json()["user_ids"] == [chosen["user_id"]]

    assert await _sees(client, headers_of(chosen), doc)
    assert not await _sees(client, headers_of(other), doc)


async def test_lifting_the_restriction_opens_it_again(client, owner, teammate, add_knowledge):
    agent = headers_of(await teammate())
    doc = await _secret(add_knowledge)
    await _restrict(client, owner, doc)
    assert not await _sees(client, agent, doc)
    r = await _restrict(client, owner, doc, restricted=False)
    assert r.json() == {"document_id": doc, "restricted": False, "role_ids": [], "user_ids": []}
    assert await _sees(client, agent, doc)


async def test_only_internal_documents_can_be_restricted(client, owner, add_knowledge):
    shared = (await add_knowledge("Prices", "Rabies vaccine: 40 AZN."))["id"]  # customer_safe
    assert (await _restrict(client, owner, shared)).status_code == 422

    doc = await _secret(add_knowledge)
    await _restrict(client, owner, doc)
    r = await client.patch(f"/api/knowledge/documents/{doc}", headers=owner, json={"visibility": "customer_safe"})
    assert r.status_code == 422
    assert (await _restrict(client, owner, doc, restricted=False, user_ids=["x"])).status_code == 422


async def test_agents_cannot_change_access(client, owner, teammate, add_knowledge):
    agent = await teammate()
    doc = await _secret(add_knowledge)
    assert (await _restrict(client, headers_of(agent), doc, user_ids=[agent["user_id"]])).status_code == 403
    assert (await client.get("/api/knowledge/access-subjects", headers=headers_of(agent))).status_code == 403


async def test_access_subjects_are_this_workspaces_roles_and_members(client, owner, teammate):
    agent = await teammate()
    role = await _role(client, owner)
    await _second_workspace(client)
    subjects = (await client.get("/api/knowledge/access-subjects", headers=owner)).json()
    assert [r["id"] for r in subjects["roles"]] == [role]
    assert agent["user_id"] in {m["user_id"] for m in subjects["members"]}
    assert len(subjects["members"]) == 2  # owner + agent, nobody from the other workspace


async def test_another_workspaces_roles_and_members_cannot_be_granted(client, owner, add_knowledge):
    other = await _second_workspace(client)
    other_role = (await client.post("/api/roles", headers=other, json={"name": "Theirs", "permissions": []})).json()
    other_user = (await client.get("/api/roles/members", headers=other)).json()[0]["user_id"]
    doc = await _secret(add_knowledge)
    assert (await _restrict(client, owner, doc, role_ids=[other_role["id"]])).status_code == 422
    assert (await _restrict(client, owner, doc, user_ids=[other_user])).status_code == 422
    # The other workspace can't see or change the document at all.
    assert (await client.get(f"/api/knowledge/documents/{doc}/access", headers=other)).status_code == 404
    assert (await _restrict(client, other, doc, restricted=False)).status_code == 404


async def test_restricted_results_are_hidden_from_other_members_search_logs(client, owner, teammate, add_knowledge):
    agent = headers_of(await teammate())
    doc = await _secret(add_knowledge)
    await _restrict(client, owner, doc)
    await client.get("/api/knowledge/search?q=salary", headers=owner)  # the owner's search is logged

    mine = (await client.get("/api/knowledge/retrieval-logs", headers=owner)).json()[0]
    assert [r["document_id"] for r in mine["results"]] == [doc]
    theirs = (await client.get("/api/knowledge/retrieval-logs", headers=agent)).json()[0]
    assert theirs["id"] == mine["id"]
    assert theirs["results"] == [] and theirs["result_count"] == 0


async def test_eval_cases_about_a_restricted_document_are_hidden(client, owner, teammate, add_knowledge):
    agent = headers_of(await teammate())
    doc = await _secret(add_knowledge)
    await client.post("/api/knowledge/evals", headers=owner, json={"question": "salary?", "expected_document_id": doc})
    await client.post("/api/knowledge/evals", headers=owner, json={"question": "parking?"})
    await _restrict(client, owner, doc)

    assert len((await client.get("/api/knowledge/evals", headers=owner)).json()) == 2
    assert [c["question"] for c in (await client.get("/api/knowledge/evals", headers=agent)).json()] == ["parking?"]
    run = (await client.post("/api/knowledge/evals/run", headers=agent, json={"audience": "staff"})).json()
    assert run["cases"] == 1


async def test_the_customer_ai_never_finds_a_restricted_document(client, owner, teammate, add_knowledge):
    vet = await teammate("vet")
    doc = await _secret(add_knowledge)
    await _restrict(client, owner, doc, user_ids=[vet["user_id"]])
    for headers in (owner, headers_of(vet)):
        hits = (await client.get("/api/knowledge/search?q=salary&audience=customer", headers=headers)).json()
        assert hits == []
