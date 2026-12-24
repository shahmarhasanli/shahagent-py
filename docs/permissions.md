# Permissions and workspace isolation

What each member may do, and how one workspace is kept apart from another.

## Permissions by module

Every staff endpoint needs a permission (`tests/test_module_permissions.py` fails on a new endpoint
without one). Owners and admins hold all of them. Custom roles (`/api/roles`) add permissions to
members. What agents get is set per workspace: `GET`/`PUT /api/roles/base/agent` (Roles page,
"What every agent can do"). `{"reset": true}` restores the defaults, marked ✓ below.

| Permission | Lets a member | Agent default |
|---|---|---|
| `conversations.read` | see the inbox, messages, live updates and AI runs | ✓ |
| `conversations.reply` | reply, write notes, change status and AI mute, start conversations, "reply with AI now" | ✓ |
| `contacts.read` / `contacts.manage` | see contacts / add, edit and delete them | ✓ / ✓ |
| `knowledge.read` / `knowledge.manage` | search and read the knowledge base / change and restrict it | ✓ / |
| `ai.draft` / `ai.manage` | draft replies with AI / change AI settings and tool access | ✓ / |
| `tools.read` / `tools.manage` | see / add, publish and delete the workspace's MCP servers and API tools | |
| `widgets.manage` | create and edit website chat widgets | |
| `subagents.read` / `subagents.manage` | see subagents / create, publish, preview and delete them | |
| `workflows.read` / `workflows.manage` | see workflows and their runs / build, run, cancel and delete them | |
| `api_keys.manage` | create, scope and revoke API keys and their webhooks (owners and admins only) | |
| `refunds.approve` | approve or decline refunds the AI may not file on its own | |
| `members.manage`, `roles.manage` | add team members; manage roles and agent defaults (owners and admins only) | |

Reading workspace setup (`GET /api/workspace`, members, roles, AI settings and usage, widgets)
stays open to every member. `GET /api/workspace` returns the caller's `permissions`, and the staff
app hides pages and buttons the member can't use. The API checks every call either way.

## Workspace isolation

Every tenant-owned table mixes in `TenantOwned`. Once a session is bound to a workspace (the
request's `Ctx` dependency does this; background work uses `tenant_session(tenant_id)`), every
query, `session.get()`, bulk update and delete is filtered to that workspace automatically, and
new rows get its `tenant_id`. Routers don't write `tenant_id` filters.

It fails closed: a query on a tenant-owned table with no workspace bound raises
`TenantScopeError`, and writing a row that belongs to another workspace raises too. The one
deliberate cross-workspace lookup (resolving a public widget key) opts out with
`.execution_options(skip_tenant_filter=True)`.
