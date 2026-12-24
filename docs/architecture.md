# Architecture

How the code is organised, how the public chat widget is protected, and how this port differs from the original.

The original is ShahAgent-BE, a private .NET application. Where these docs name it, they only say where an idea came from; you don't need it.

## Layout

Vertical slices: code is grouped by feature, and each feature is split into one file per use case.
Feature names match ShahAgent-BE's `Features/<Module>`, and a slice matches a BE
`Features/<Module>/Cqrs/<UseCase>` handler, so modules port one to one.

```
app/
  main.py                 FastAPI app, CORS, mounts every feature router
  config.py               settings from .env
  db.py                   engine, session, Base, run_migrations
  security.py             password hashing, JWTs (access, widget session, stream ticket)
  core/
    tenancy.py            automatic workspace isolation (docs/permissions.md)
    deps.py               auth + workspace resolution, role checks
    ratelimit.py          sliding-window limits for public endpoints
    observability.py      request / workspace / run IDs on log lines, X-Request-Id, JSON logs
    tracing.py            OpenTelemetry spans (off unless OTEL_EXPORTER_OTLP_ENDPOINT is set)
    metrics.py            Prometheus /metrics (off unless METRICS_ENABLED)
    events.py             in-process pub/sub for SSE
    storage.py            uploaded files (local folder; S3/R2 later behind the same interface)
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
    roles/                permission catalog, custom roles, access grants for restricted items
    auth/                 register, login
    conversations/        conversations, messages, staff inbox
    ai/                   llm.py (model layer, one profile per provider), graph.py (agent loop
                          as a LangGraph graph), checkpoints.py (paused runs), pricing.py (USD
                          costs), worker.py (approval expiry, run retention), tools, settings,
                          usage + limits, run log, refund approvals
    knowledge/            ingestion queue + worker, stored files, parsing, structured chunking,
                          AZ/TR keyword terms, scanned pages via Claude, embeddings, hybrid search,
                          reranking, passage shaping, retrieval log, contextual
                          retrieval, evaluation sets
    widget/               widget admin + public visitor API
    mcp_connectors/       remote MCP servers, popular-server catalog, MCP OAuth
    api_tools/            REST API connections and HTTP tools, OpenAPI import
    subagents/            helper agents the AI calls as one tool
    workflows/            reusable jobs (input, AI and tool steps, output), run queue + worker,
                          public API (/api/v1) for API keys
    api_keys/             workspace API keys, webhooks and their delivery worker
frontend/                 Streamlit staff app
  app.py                  shell: sidebar and navigation built from the feature list
  core/                   HTTP client, i18n, UI helpers
  features/<module>/      api.py (calls), page.py (UI), strings.py (EN + AZ), PAGE spec
migrations/               Alembic: env.py (async) and versions/ (one file per schema change)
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

## Public widget protection

- Rate limits: new sessions per IP per hour, and messages per IP and per session per minute
  (`WIDGET_*` settings). Over the limit returns 429 with `Retry-After`.
- Monthly AI limits per workspace, in tokens and/or USD (see [AI usage, cost and limits](ai.md#ai-usage-cost-and-limits)). Once one
  is reached, the AI stops replying and posts an internal note naming that limit.
- Each widget session creates a new contact. The email a visitor types is saved but marked
  unverified, and it is never used to attach them to an existing customer. Staff can merge
  contacts. Linking returning visitors automatically needs email verification first (not ported yet).
- The session token is only sent in the `Authorization` header. To open the SSE stream, the widget
  exchanges it for a 60-second, single-use ticket (`POST /api/public/widget/session/stream-ticket`)
  and passes that in the URL, so the long-lived token never lands in server logs.

## Differences from the .NET app

| .NET ShahAgent-BE | This port |
|---|---|
| A separate database per tenant | One shared database, filtered automatically by `tenant_id` |
| Qdrant vectors + BM25 | pgvector + Postgres full-text search in the main database, so the tenant filter covers vectors too |
| Redis pub/sub, locks, Quartz jobs | In-process SSE, locks, rate limits and FastAPI background tasks (fine for one worker; move to Redis + a job queue to scale) |
| EF migrations | Alembic migrations, applied on startup or as a deploy step |
| About 50 modules | The core: sign-in, workspaces, roles, contacts, conversations, AI, knowledge base, tools, subagents, workflows, API keys and the web widget |

Next modules to port, in a sensible order: WhatsApp/Telegram/Instagram channels (they call the
same `add_message` + `agent.respond` path), the follow-up automation worker, tasks, then
calendar/consultations.
