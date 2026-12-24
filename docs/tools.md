# Tools, subagents and workflows

What a workspace can add without code: tools from MCP servers and APIs, helper agents, and reusable jobs.

## Workspace tools

Workspaces add their own tools from MCP servers (Tools page, "MCP servers" tab) and REST APIs
("API tools" tab). Both need `tools.read` to see and `tools.manage` to change.

**MCP servers** (`app/features/mcp_connectors`, like ShahAgent-BE `McpConnectors`): remote servers
over Streamable HTTP, with no auth, a bearer token, an API key header, basic auth or OAuth sign-in.

1. `POST /api/tools/mcp-servers` connects one (`PATCH`, `DELETE`, `GET /{id}` as usual), and
   `POST .../{id}/test` checks the endpoint and credential.
2. `POST .../{id}/discover` lists the server's tools, and `POST .../{id}/import {"names": [...]}`
   turns chosen ones into workspace tools named `<server slug>_<tool>` (at most 36 characters).
3. `PATCH /api/tools/mcp-tools/{id}` publishes a tool and picks its use cases. New tools are
   unpublished and enabled for suggested replies only, so nothing reaches customers without a
   choice. `POST .../{id}/test {"arguments": {...}}` runs it once and shows what the AI would read.

Each call opens a short MCP session and closes it. Tools the server marks `readOnlyHint` count as
read-only; the others are shown as "Changes data". Local stdio servers aren't supported.

**Popular servers** (the tab opens on them while a workspace has no server): 20 hosted MCP servers
(Linear, Notion, Slack, HubSpot, Stripe, GitHub, Shopify, the Google servers ...), the same list as
ShahAgent-BE's catalog (`app/features/mcp_connectors/catalog.py`). `GET /api/tools/mcp-catalog`
lists them with this workspace's server for each; `POST /api/tools/mcp-catalog/{id}/connect` with
`fields` (Shopify store, Zendesk subdomain, Intercom region) connects one:

- GitHub, Intercom and Paddle take a personal `access_token`: the server is saved as a bearer server
  and its tools are discovered at once.
- Everything else signs in with **MCP OAuth** (`app/features/mcp_connectors/oauth.py`). The answer
  carries an `authorize_url` to open in the browser. The vendor sends the browser back to
  `GET /api/tools/mcp-oauth/callback`, which stores the tokens and discovers the tools; the staff
  app waits for it and opens the server.
- The client comes from automatic registration (RFC 7591) when the vendor offers it, otherwise from
  the platform app in `MCP_OAUTH_PLATFORM_CLIENTS` (the Google servers:
  `{"google": {"client_id": "...", "client_secret": "..."}}`), otherwise the answer has
  `needs_oauth_client` and the `redirect_uri` to register, and staff paste `oauth_client_id` and
  `oauth_client_secret`.
- A manual server can use `auth_type: "oauth"` too; `POST /api/tools/mcp-servers/{id}/oauth/start`
  signs in (again).

How sign-in works: discovery reads the server's protected-resource and authorization-server
metadata (S256 PKCE required, https endpoints), every call goes through the outbound guard, and the
`state` is a 10-minute signed token holding the workspace, server and a one-time nonce. Tokens and
client secrets are encrypted (`SECRETS_ENCRYPTION_KEY`) and never returned. An access token is
refreshed a minute before it expires, once even under concurrent calls; a refused refresh or a 401
marks the server "Sign in again", and the AI gets a `permission` tool error. A sign-in grants the
whole workspace that account's access.

The redirect URI is `PUBLIC_API_URL` (default `http://localhost:8000`) + `/api/tools/mcp-oauth/callback`,
so set `PUBLIC_API_URL` to the API's public address in production.

**API tools** (`app/features/api_tools`, like ShahAgent-BE `ApiTools`): one tool is one HTTP request
to a connected REST API.

1. `POST /api/tools/api-connections` connects an API: base URL, default headers (sent on every call,
   not secret) and no auth, a bearer token, an API key header or basic auth (`user:password`).
   `POST .../{id}/test {"path": "/health"}` sends one GET to check the address and credential.
2. `POST /api/tools/api-tools` defines a tool on it: method, path (`/orders/{order_id}`) and
   parameters, each with a location (`path`, `query`, `header` or `body`), type, description and
   whether it is required. The input schema is generated from them, strict unless a parameter is an object
   (optional values become nullable). Path values are URL-encoded as one segment, null optional values
   are left out, a GET has no body, and a parameter can't set `Authorization` or other reserved
   headers. The name the AI sees is `<connection slug>_<name>`.
3. New tools are unpublished and enabled for suggested replies only; a GET is read-only, any other
   method "Changes data". `PATCH /api/tools/api-tools/{id}` publishes and edits it, and
   `POST .../{id}/test {"arguments": {...}}` calls the API once and shows the request and the result.

**From an OpenAPI spec** (Import tab): `POST /api/tools/api-connections/{id}/openapi/preview` with
`{"spec": "<JSON or YAML>"}` or `{"url": "https://..."}` (fetched through the same outbound guard)
lists each GET, POST, PUT, PATCH and DELETE operation as the tool it would become: its name (from
`operationId`, else the method and path), parameters and, for operations that can't work, the
reason. `POST .../openapi/import` with the same source and the chosen `keys` (`"GET /orders/{id}"`)
creates them, unpublished and for suggested replies unless `publish` / `use_cases` say otherwise.

- OpenAPI 3.x only (Swagger 2 is refused), at most 2 MB and 500 operations, 100 imported at once.
- Path, query and header parameters come from the path item and the operation, local `$ref`s are
  resolved (external ones aren't fetched), and a JSON request body's top-level fields (with `allOf`)
  become body parameters.
- Headers the connection sets (`Authorization`, `Content-Type` ...) and optional cookies are left out.
  A required cookie, a body that isn't a JSON object, or a parameter name that can't be used makes
  the operation unimportable.
- Paths are added to the connection's base URL; the preview warns when the spec's `servers` differ.

An HTTP status the API returns reaches the AI as a tool error: 401/403 as `permission` (check the
connection's credential), 429 and 5xx as retryable `transient`, other 4xx as `business`.

What every workspace tool relies on:

- Other modules hand tools to the agent with `register_tool_provider` (`app/features/ai/tools.py`).
  A provider returns the workspace's published tools; their `audiences` are the places they are
  enabled ("Customer chats" = `customer`, "Suggested replies" = `staff`). They are loaded in the
  run's short prepare session, go through the same pre-tool hooks and access rules, and can never
  take a built-in tool's name.
- Imported schemas often can't be strict, so such a tool is sent with `strict: false` and its
  arguments are checked against its schema before it runs (a `validation` error otherwise).
- Calls to workspace URLs go through `app/core/outbound.py`: https only, every address and redirect
  checked against private, loopback and link-local ranges, with a timeout and a response size cap
  (`OUTBOUND_*` settings). `OUTBOUND_ALLOW_PRIVATE=true` allows local servers in development only.
- Credentials are encrypted with `SECRETS_ENCRYPTION_KEY` (a Fernet key, `app/core/secrets.py`)
  and never returned by the API. Make one with
  `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.

- A restricted tool is offered to a member's draft only if they hold its permissions **and** hold
  `ai.manage` or are granted it, by name or through an active custom role. Restricted with nobody
  chosen leaves it to `ai.manage` holders.
- Rules apply to staff runs only. Customer-only tools can't be restricted (422).
- Grants share the `access_grants` table with restricted documents, so deleting or deactivating a
  role, or taking it from a member, revokes the access at once.

## Subagents

A subagent (`app/features/subagents`, like ShahAgent-BE's `Ai/Orchestrators`) is a helper agent with
its own instructions, model and a few tools. The main AI sees it as **one tool** (`agent_<name>`),
which keeps its tool list short and lets staff build focused helpers without code. Staff page:
Subagents (Setup, Tools and Preview tabs). Reading needs `subagents.read`, changing and previews
`subagents.manage`.

- `POST /api/subagents` creates one (`GET`, `PATCH`, `DELETE /{id}` as usual). New subagents are
  unpublished and enabled for suggested replies only. `GET /api/subagents/tool-catalog` lists the
  tools it may use (built-in and the workspace's published MCP and API tools) and which subagent
  has each.
- **Arguments:** `forward` (the main AI writes one `request`) or `structured` (named parameters;
  optional ones are nullable, so the schema stays strict). They reach the subagent wrapped as data,
  never as instructions.
- **Running:** a call is an ordinary agent run (`ai.service.run_subagent`) with the subagent's
  instructions, model, effort and tools, limited by `max_tool_calls` and `timeout_s`. It acts as the
  run that called it: a customer chat's subagent gets customer tools only, a draft's only what that
  team member may use, and every pre-tool hook applies. Approvals are off, so an over-limit refund
  goes to a human. It is saved as its own run (purpose `subagent`, `parent_run_id` = the caller's
  run) and counts against the monthly limits; the inbox run log shows it under its parent.
- **Answer:** one JSON object, `answer`, `findings` (claim, evidence, source, location, date),
  `conflicts` and `gaps`. Text that isn't JSON is passed on as the plain answer.
- **Failures** reach the main AI as tool errors with the subagent's last tool results
  (`partial_results`): a timeout is `transient` and retryable, a reached limit, a refusal or used-up
  calls `business`, a provider failure `transient`.
- **Rules on save (422):** a tool belongs to at most one subagent; while that subagent is published,
  the tool is hidden from the main AI and used only through it. A subagent can't use another
  subagent, an unknown or unpublished tool, or a provider this server doesn't offer. A tool that
  won't work in a chosen use case (a staff tool in customer chats) is saved with a `warnings` entry.
- `POST /api/subagents/{id}/preview {"arguments": {...}}` runs it once as the caller, published or
  not, and returns the answer, findings, tool calls, tokens and time. Its tools really run.
- A subagent is restricted to roles and members like any tool (`PUT /api/ai/tools/{name}/access`).

## Workflows

A workflow (`app/features/workflows`) is a named, reusable job a workspace builds without code: the
input it takes, steps run in order, and the output it returns. Staff page: Workflows (Setup, Steps
and Run tabs). Reading needs `workflows.read`; building, running and cancelling `workflows.manage`.
Neither is an agent default.

- `POST /api/workflows` creates one (`GET`, `PATCH`, `DELETE /{id}` as usual). Its `slug` is unique
  in the workspace (outside systems will start workflows by it). `input_fields` are typed
  (`string`, `number`, `integer`, `boolean`, `object`) and checked when a run starts (422).
- **Steps** (at most 20), each with a `key`, a `name`, an optional **"run only if"** condition
  (`equals`, `not_equals`, `contains`, `is_empty`, `is_not_empty`) and `on_error` (`stop`, the
  default, or `continue`):
  - **AI step:** instructions, a prompt, the tools and subagents it may use (at most 30), provider,
    model, effort and `max_tool_calls` (default: the workspace's). With `output_fields` it returns JSON
    with those fields (one extra structured call after the tool loop), otherwise text.
  - **Tool step:** calls one tool directly with no model: built-in, MCP, API tool or subagent. Its
    arguments are checked against the tool's input schema before it runs.
- **Templates** connect them: `{{input.order_id}}`, `{{steps.lookup.output}}`,
  `{{steps.classify.output.category}}`. Lookups only, no code. A tool argument that is a single
  reference keeps its type; values inserted in a prompt are wrapped in `<data>` and the system prompt
  treats them as data, not instructions. On save, a reference to an unknown field or a later step,
  an unknown tool, a duplicate key or an unavailable model is refused (422). A tool the saver can't
  use themselves, or a data-changing tool in a "continue" step, is saved with a `warnings` entry.
  `output` is a template too; empty returns the last completed step's output.
- `GET /api/workflows/step-catalog` lists the tools the caller may use in a step, with their input
  schemas.
- **Running:** `POST /api/workflows/{id}/runs {"input": {...}}` answers **202** with a queued run.
  A worker in the API process (`app/features/workflows/worker.py`) claims runs from a Postgres queue
  (`FOR UPDATE SKIP LOCKED`, so several processes can share them; one run at a time per process).
  Statuses: `queued → running → completed`, or `failed` / `cancelled`. `GET /api/workflows/runs/{id}`
  shows each step's status (`completed`, `failed`, `skipped`), output (cut to 20 000 characters),
  error, tool calls, tokens and time; `GET /api/workflows/{id}/runs` is the history. A run keeps a
  snapshot of the definition it ran.
- **A manual run acts as the member who started it:** their permissions, custom roles and the
  workspace's tool rules are rebuilt when it executes, so steps get only the staff tools that member
  may use, and every pre-tool hook applies. A member who left the workspace can't have runs executed.
  A run an API key started acts as that key instead (see [Public API](public-api.md)).
- Each AI step is an ordinary AI run (purpose `workflow`, `workflow_run_id` set), so it counts against
  the monthly limits and shows on the AI usage page; a reached limit fails the step.
- `POST /api/workflows/runs/{id}/cancel` cancels a queued run at once and stops a running one before
  its next step. `max_run_seconds` (default 600) is checked between steps.
- Runs are never retried: tools can change data, so a run left `running` by a crashed worker is
  marked failed ("interrupted") after `WORKFLOW_RUN_LEASE_SECONDS` (1800). Runs are deleted after
  `WORKFLOW_RUN_DAYS` (90). `WORKFLOW_WORKER_ENABLED=false` turns the worker off in that process
  (tests do this and run queued runs with `worker.drain()`); it polls every
  `WORKFLOW_WORKER_POLL_SECONDS` (2) and wakes at once when a run is queued in the same process.
