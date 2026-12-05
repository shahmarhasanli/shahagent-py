# shahagent-py

The core of ShahAgent rebuilt with Python, FastAPI and Claude. It covers multi-tenant workspaces,
contacts, conversations, an AI agent that answers customers using tools, a knowledge base, and
the website chat widget. It is a smaller version of `../ShahAgent-BE` (.NET) that you can extend
one module at a time.

## Run

```powershell
cd shahagent-py
copy .env.example .env      # then set ANTHROPIC_API_KEY and JWT_SECRET
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

- API docs: http://localhost:8000/docs
- Widget test page: http://localhost:8000/demo/widget?key=<widget_key>
- Tests (no API key needed, Claude is faked): `uv run pytest`

### Staff app (Streamlit)

With the API running, start the staff frontend in a second terminal:

```powershell
uv run --group frontend streamlit run frontend/app.py
```

It opens on http://localhost:8501 and covers sign-in/registration, the inbox (replies, internal
notes, AI mute, status, AI run log, "test as customer"), contacts, the knowledge base, AI settings
and usage, web widgets and the team. It only talks to the API (`SHAHAGENT_API_URL`, default
`http://127.0.0.1:8000`), so workspace isolation is still enforced server-side. The inbox refreshes
by polling every few seconds instead of using the SSE stream. UI strings live in each feature's
`strings.py` (EN and AZ; a test fails if one is missing).

SQLite is used by default. For Postgres, run `uv sync --extra postgres` and set
`DATABASE_URL=postgresql+asyncpg://...`.

## Quick tour

1. `POST /api/auth/register` creates a user and a workspace and returns a token plus workspace ids.
2. Send `Authorization: Bearer <token>` and `X-Tenant-Id: <workspace id>` on every staff call.
3. `POST /api/knowledge/documents/text` (or `/upload` for PDF/TXT/MD) adds knowledge.
4. `PATCH /api/ai/settings` sets the business prompt, assistant name, model, effort and monthly
   token limit. `GET /api/ai/usage` shows this month's token use.
5. `POST /api/widgets` returns a `widget_key`. Open the demo page with it and chat.
6. Staff inbox: `GET /api/conversations`, `GET /api/conversations/stream` (SSE),
   `POST /api/conversations/{id}/messages` (reply or internal note), and `PATCH` with
   `is_ai_muted` to take over from the AI.

## Layout

Vertical slices: code is grouped by feature, and each feature is split into one file per use case.
Feature names match ShahAgent-BE's `Features/<Module>`, and a slice matches a BE
`Features/<Module>/Cqrs/<UseCase>` handler, so modules port one to one.

```
app/
  main.py                 FastAPI app, CORS, mounts every feature router
  config.py               settings from .env
  db.py                   engine, session, Base
  security.py             password hashing, JWTs (access, widget session, stream ticket)
  core/
    tenancy.py            automatic workspace isolation (see below)
    deps.py               auth + workspace resolution, role checks
    ratelimit.py          sliding-window limits for public endpoints
    events.py             in-process pub/sub for SSE
  features/
    __init__.py           FEATURES list: loads models and routers
    contacts/             (every module has the same shape)
      models.py           entities
      schemas.py          DTOs shared by several slices (ContactOut)
      dependencies.py     shared loaders (get_contact_or_404)
      service.py          logic shared with other slices or modules (when needed)
      router.py           composes the slices under /contacts
      use_cases/
        create_contact.py   request model + endpoint + logic for one use case
        list_contacts.py
        ...
    workspaces/           tenants, users, memberships, teammates
    auth/                 register, login
    conversations/        conversations, messages, staff inbox
    ai/                   agent loop, tools, settings, usage + budgets, run log
    knowledge/            chunking, PDF/text extraction, BM25 search
    widget/               widget admin + public visitor API
frontend/                 Streamlit staff app
  app.py                  shell: sidebar and navigation built from the feature list
  core/                   HTTP client, i18n, UI helpers
  features/<module>/      api.py (calls), page.py (UI), strings.py (EN + AZ), PAGE spec
static/widget-demo.html
tests/
```

Rules of the layout:
- A slice never imports another slice. Shared code lives in the module's `service.py`,
  `dependencies.py`, `schemas.py` or `models.py`, and other modules use only those.
- A request model used by one slice lives in that slice. Response models used in several places
  live in `schemas.py`.
- To add a module, create `app/features/<name>/` and add it to `FEATURES`; `main.py` mounts it.
  The frontend works the same way with `FEATURE_PACKAGES` in `frontend/features/__init__.py`.

## Workspace isolation

Every tenant-owned table mixes in `TenantOwned`. Once a session is bound to a workspace (the
request's `Ctx` dependency does this; background work uses `tenant_session(tenant_id)`), every
query, `session.get()`, bulk update and delete is filtered to that workspace automatically, and
new rows get its `tenant_id`. Routers don't write `tenant_id` filters.

It fails closed: a query on a tenant-owned table with no workspace bound raises
`TenantScopeError`, and writing a row that belongs to another workspace raises too. The one
deliberate cross-workspace lookup (resolving a public widget key) opts out with
`.execution_options(skip_tenant_filter=True)`.

## Public widget protection

- Rate limits: new sessions per IP per hour, and messages per IP and per session per minute
  (`WIDGET_*` settings). Over the limit returns 429 with `Retry-After`.
- Monthly AI token budget per workspace (`AI_DEFAULT_MONTHLY_TOKEN_LIMIT`, overridable per
  workspace). Over budget, the AI stops replying and posts an internal note asking staff to reply.
- Each widget session creates a new contact. The email a visitor types is saved but marked
  unverified, and it is never used to attach them to an existing customer. Staff can merge
  contacts. Linking returning visitors automatically needs email verification first (not ported yet).
- The session token is only sent in the `Authorization` header. To open the SSE stream, the widget
  exchanges it for a 60-second, single-use ticket (`POST /api/public/widget/session/stream-ticket`)
  and passes that in the URL, so the long-lived token never lands in server logs.

## How the agent works

When a customer message arrives, a background task runs `agent.respond`:

- It skips the reply if AI is disabled for the workspace, muted for the conversation, the
  latest customer message already has a reply, or the monthly token budget is spent.
  A per-conversation lock stops double replies.
- It holds no database connection while Claude is generating: it reads what it needs in one
  short session, each tool opens its own, and the result is saved in another. If staff take over
  during generation, the AI's reply is discarded.
- It maps history to Claude turns. Staff messages are labelled `[Staff]`. Internal notes and
  system messages are never sent to the model.
- It calls the Messages API with strict tool schemas, `output_config.effort`, prompt caching, and
  server-side refusal fallback. It loops while Claude calls tools.
- It saves the reply, pushes it over SSE to the widget and the inbox, and records an `AiRun`
  with tokens, tool calls and errors (`GET /api/ai/conversations/{id}/runs`).
- If Claude refuses, the conversation goes to a human instead of leaving the customer with no reply.

To add a tool, write a handler in `app/features/ai/tools.py` and register it in `TOOLS`
(the `add-ai-tool` Claude skill walks through it).

### Tool errors, identity checks and refunds

- Tool failures go back to Claude as JSON: `error_category` (`transient`, `validation`,
  `business`, `permission`), `is_retryable`, a message and an optional `customer_message`.
  A transient database error is retried once inside the tool before it is reported.
- `PRE_TOOL_HOOKS` run before every tool call and enforce rules in code, not in the prompt:
  - `require_verified_customer`: `request_refund` is blocked until `verify_customer` has passed in
    this conversation.
  - `refund_limit`: refunds above `AI_REFUND_AUTO_LIMIT` (default 100) are not filed. The
    conversation goes to a human with a structured note (reason, request, verified or not, next step).
- `verify_customer` needs both the email and the phone on file to match. Email alone isn't enough,
  because the widget links visitors to a contact by the email they type. Details the AI saved from
  the chat are marked `unverified_fields` on the contact and never count, and the AI can't replace
  an email or phone already on file. After `AI_MAX_VERIFICATION_ATTEMPTS` (default 3) failures,
  the check is refused.
- Verification, failed checks, refund requests and handoffs are stored as internal notes with
  `meta.event`, so staff see them in the inbox and they carry over between replies.

## Differences from the .NET app

| .NET ShahAgent-BE | This port |
|---|---|
| A separate database per tenant | One shared database, filtered automatically by `tenant_id` |
| Qdrant vectors + BM25 | BM25 only, computed at query time (add pgvector/Qdrant when the KB grows) |
| Redis pub/sub, locks, Quartz jobs | In-process SSE, locks, rate limits and FastAPI background tasks (fine for one worker; move to Redis + a job queue to scale) |
| EF migrations | `create_all` on startup (add Alembic before production) |
| About 50 modules | Core only: auth, workspaces, contacts, conversations, AI, KB, web widget |

Next modules to port, in a sensible order: WhatsApp/Telegram/Instagram channels (they call the
same `add_message` + `agent.respond` path), the follow-up automation worker, tasks, then
calendar/consultations.
