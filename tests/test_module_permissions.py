"""Module permissions: every staff endpoint needs one, and a workspace can narrow what agents do."""

from fastapi.routing import APIRoute

from app.core.deps import get_tenant_context
from app.features.roles.service import DEFAULT_AGENT_PERMISSIONS, PERMISSIONS
from app.main import app
from tests.conftest import headers_of
from tests.test_hardening import _second_workspace

# Staff endpoints any member may call: reading workspace setup, not customer data.
OPEN_TO_EVERY_MEMBER = {
    ("GET", "/api/workspace"),
    ("GET", "/api/workspace/members"),
    ("GET", "/api/ai/settings"),
    ("GET", "/api/ai/usage"),
    ("GET", "/api/widgets"),
    ("GET", "/api/roles"),
    ("GET", "/api/roles/permissions"),
    ("GET", "/api/roles/members"),
    ("GET", "/api/roles/base/agent"),
}


def _calls(dependant) -> list:
    out = [dependant.call]
    for d in dependant.dependencies:
        out += _calls(d)
    return out


def _api_routes(routes, prefix: str = ""):
    """(full path, APIRoute) for every route, including those of included routers. Recent FastAPI
    keeps included routers as wrappers in `app.routes`, with their prefix on the wrapper."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route
        elif hasattr(route, "original_router"):
            yield from _api_routes(route.original_router.routes, prefix + route.include_context.prefix)


def _staff_routes() -> list[tuple[str, APIRoute]]:
    return [(path, r) for path, r in _api_routes(app.routes) if get_tenant_context in _calls(r.dependant)]


def test_every_staff_endpoint_needs_a_permission():
    staff = _staff_routes()
    assert len(staff) > 40  # the walk really reaches the feature routers
    unguarded = []
    for path, route in staff:
        guarded = any(getattr(c, "permission", None) in PERMISSIONS for c in _calls(route.dependant))
        for method in route.methods:
            if not guarded and (method, path) not in OPEN_TO_EVERY_MEMBER:
                unguarded.append(f"{method} {path}")
    assert not unguarded, f"staff endpoints without a permission: {unguarded}"
    opened = {(m, p) for p, r in staff for m in r.methods}
    assert OPEN_TO_EVERY_MEMBER <= opened, f"stale entries: {OPEN_TO_EVERY_MEMBER - opened}"


async def test_agents_keep_what_they_could_do_before(client, owner, teammate):
    agent = headers_of(await teammate())
    me = (await client.get("/api/workspace", headers=agent)).json()
    assert set(me["permissions"]) == DEFAULT_AGENT_PERMISSIONS
    defaults = (await client.get("/api/roles/base/agent", headers=agent)).json()
    assert defaults == {"permissions": sorted(DEFAULT_AGENT_PERMISSIONS), "is_default": True}
    assert (await client.post("/api/contacts", headers=agent, json={"name": "Ann"})).status_code == 201
    assert (await client.post("/api/widgets", headers=agent, json={"name": "W"})).status_code == 403


async def test_narrowing_agent_defaults_takes_access_away_and_a_role_gives_it_back(client, owner, teammate):
    agent = await teammate()
    r = await client.put("/api/roles/base/agent", headers=owner, json={"permissions": ["conversations.read"]})
    assert r.status_code == 200 and r.json() == {"permissions": ["conversations.read"], "is_default": False}

    assert (await client.get("/api/contacts", headers=headers_of(agent))).status_code == 403
    assert (await client.get("/api/conversations", headers=headers_of(agent))).status_code == 200
    assert (await client.get("/api/contacts", headers=owner)).status_code == 200  # owners unaffected

    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Sales", "permissions": ["contacts.read"]})
    ).json()
    await client.put(f"/api/roles/members/{agent['user_id']}", headers=owner, json={"role_ids": [role["id"]]})
    assert (await client.get("/api/contacts", headers=headers_of(agent))).status_code == 200

    r = await client.put("/api/roles/base/agent", headers=owner, json={"reset": True})
    assert r.json()["is_default"] is True


async def test_agent_defaults_accept_only_permissions_a_role_could_carry(client, owner, teammate):
    agent = headers_of(await teammate())
    for codes in (["roles.manage"], ["members.manage"], ["nope.read"]):
        r = await client.put("/api/roles/base/agent", headers=owner, json={"permissions": codes})
        assert r.status_code == 422, codes
    assert (await client.put("/api/roles/base/agent", headers=agent, json={"reset": True})).status_code == 403


async def test_admins_always_hold_every_permission(client, owner, teammate):
    admin = headers_of(await teammate("admin", role="admin"))
    await client.put("/api/roles/base/agent", headers=owner, json={"permissions": []})
    me = (await client.get("/api/workspace", headers=admin)).json()
    assert set(me["permissions"]) == set(PERMISSIONS)


async def test_another_workspaces_agent_defaults_dont_apply(client, owner, teammate):
    other = await _second_workspace(client)
    await client.put("/api/roles/base/agent", headers=other, json={"permissions": []})
    agent = headers_of(await teammate())
    assert (await client.get("/api/contacts", headers=agent)).status_code == 200
