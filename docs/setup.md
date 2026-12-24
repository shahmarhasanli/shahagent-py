# Setup

The database, migrations, the staff app, and a first tour of the API. To get started, follow the [README](../README.md).

## Staff app (Streamlit)

With the API running, start the staff frontend in a second terminal:

```powershell
uv run --group frontend streamlit run frontend/app.py
```

It opens on http://localhost:8501 and covers sign-in/registration, the inbox (replies, internal
notes, AI mute, status, AI run log, "test as customer"), contacts, the knowledge base, AI settings
and usage, tools (built-in tools, MCP servers and REST API tools), subagents, workflows, API keys, web widgets and the team. It only talks to the API (`SHAHAGENT_API_URL`, default
`http://127.0.0.1:8000`), so workspace isolation is still enforced server-side. The inbox refreshes
by polling every few seconds instead of using the SSE stream. UI strings live in each feature's
`strings.py` (EN and AZ; a test fails if one is missing).

## Database

PostgreSQL with the [pgvector](https://github.com/pgvector/pgvector) extension (0.8 or newer).
`docker-compose.yml` starts one with user, password and database all set to `shahagent`, which
matches the default `DATABASE_URL`. For another server set
`DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/db`. The first migration runs
`CREATE EXTENSION IF NOT EXISTS vector`, so its role must be allowed to (or create the extension
once by hand).

## Migrations (Alembic)

The schema lives in `migrations/versions/`. On startup the app applies any pending migrations
(`DB_AUTO_MIGRATE=true`, the default). With several workers or a deploy pipeline, set it to
`false` and run the upgrade as a deploy step instead, so it runs once.

```powershell
uv run alembic upgrade head                                  # apply pending migrations
uv run alembic revision --autogenerate -m "add tasks table"  # after changing models; review the file
uv run alembic downgrade -1                                  # undo the last one
uv run alembic check                                         # fails if models and DB differ
```

Autogenerate is a draft: read it before committing. It doesn't handle extensions, data changes
or renames (it sees a drop plus an add), and it can miss changes to pgvector or generated columns.
The tests build their database from the migrations, and `tests/test_migrations.py` fails when a
model changes without a migration.

A database created before migrations existed (by the old `create_all` startup) stops the app
with a clear error. If its schema is current, run `uv run alembic stamp head` once; otherwise
recreate it.

## Quick tour

1. `POST /api/auth/register` creates a user and a workspace and returns a token plus workspace ids.
2. Send `Authorization: Bearer <token>` and `X-Tenant-Id: <workspace id>` on every staff call.
3. `POST /api/knowledge/documents/text` (or `/upload` for PDF, DOCX, XLSX, PPTX, HTML, TXT, MD, CSV
   or JSON) adds knowledge. Pass `visibility: customer_safe` for documents the AI may use with
   customers; the default is `internal` (staff only). It answers 202 and indexes in the
   background; `GET /api/knowledge/documents` shows the status.
4. `PATCH /api/ai/settings` sets the business prompt, assistant name, provider, model, effort and
   the monthly token and USD limits. `GET /api/ai/usage` shows this month's tokens, cost and breakdown.
5. `POST /api/widgets` returns a `widget_key`. Open the demo page with it and chat.
6. Staff inbox: `GET /api/conversations`, `GET /api/conversations/stream` (SSE),
   `POST /api/conversations/{id}/messages` (reply or internal note), and `PATCH` with
   `is_ai_muted` to take over from the AI.
