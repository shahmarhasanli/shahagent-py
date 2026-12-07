# shahagent-py

The core of ShahAgent rebuilt with Python, FastAPI and Claude. It covers multi-tenant workspaces,
contacts, conversations, an AI agent that answers customers using tools, a knowledge base, and
the website chat widget. It is a smaller version of `../ShahAgent-BE` (.NET) that you can extend
one module at a time.

## Run

```powershell
cd shahagent-py
copy .env.example .env      # then set ANTHROPIC_API_KEY, JWT_SECRET and (optional) VOYAGE_API_KEY
docker compose up -d db     # PostgreSQL 17 with pgvector on localhost:5432
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

- API docs: http://localhost:8000/docs
- Widget test page: http://localhost:8000/demo/widget?key=<widget_key>
- Tests (no API keys needed, Claude and embeddings are faked): `uv run pytest`. They need the
  database container running and use a separate `shahagent_test` database, created on first run
  (override with `TEST_DATABASE_URL`).

### Staff app (Streamlit)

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

### Database

PostgreSQL with the [pgvector](https://github.com/pgvector/pgvector) extension (0.8 or newer).
`docker-compose.yml` starts one with user, password and database all set to `shahagent`, which
matches the default `DATABASE_URL`. For another server set
`DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/db`. The first migration runs
`CREATE EXTENSION IF NOT EXISTS vector`, so its role must be allowed to (or create the extension
once by hand).

### Migrations (Alembic)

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

### Knowledge ingestion

Uploads and pasted text are stored as files (`STORAGE_DIR`, default `./storage`) and indexed in
the background, so the endpoints answer **202** with status `uploaded` at once. A worker inside the
API process (`app/features/knowledge/worker.py`) claims jobs from a Postgres queue with
`FOR UPDATE SKIP LOCKED`, so several API processes can share the work safely. Document statuses:
`uploaded → processing → ready`, or `failed` with the reason in `error`.

- An unreadable or empty file fails at once; retrying can't fix it.
- A temporary failure (embeddings API down) is retried with backoff: 15 s, doubling, up to
  `KNOWLEDGE_INGESTION_MAX_ATTEMPTS` (3). If embeddings still fail on the last attempt, the document
  is indexed for keyword search only, and `error` says so.
- `POST /api/knowledge/documents/{id}/reprocess` indexes the stored file again. A ready document
  stays searchable on its current version until the new one is written.
- A job left `processing` by a crashed worker is retried after `KNOWLEDGE_INGESTION_LEASE_SECONDS`.
- `KNOWLEDGE_WORKER_ENABLED=false` turns the worker off in that process (tests do this and run
  jobs with the `ingest` fixture).

Documents added before stored files existed (migration 0002) have no file, so they can't be
reprocessed; upload them again.

### Formats, structure and scanned pages

Every format is parsed into the same blocks (headings, paragraphs, list items, table rows), then
chunked by structure (`app/features/knowledge/parsing.py`, `chunking.py`):

| Format | What is kept |
|---|---|
| PDF | text per page, with page numbers; scanned pages are read by Claude (below) |
| DOCX | Word heading styles as headings, lists, tables |
| XLSX | one section per sheet, every row labelled with its column headers |
| PPTX | slide titles as headings, slide numbers as pages, tables, speaker notes |
| HTML | h1–h6, paragraphs, lists, tables; scripts, styles and navigation are dropped |
| CSV | rows labelled "Header: value", delimiter detected (`,` `;` or tab) |
| MD, TXT, JSON | `#` headings, bullets, Markdown tables; short Title Case lines count as headings |

Old binary Office files (.doc, .xls, .ppt) are refused with 415: save them in the new format.

A chunk never crosses a heading of its own level or higher, starts with its heading, and records
its heading path ("Prices › Vaccination") and page range. Long paragraphs are split at sentence
boundaries, and the last sentences of a chunk are repeated at the start of the next one. Search
results and the AI tool return the section and pages with each excerpt.

Scanned PDF pages (images with almost no text) are sent to Claude one page at a time and come back
as Markdown. This counts against the workspace's monthly AI limits (it shows in `GET /api/ai/usage`).
With a limit reached, scanned pages are skipped and `error` says so. The text is cached on the
document, so reprocessing doesn't pay again. Settings: `KNOWLEDGE_OCR_ENABLED` (true),
`KNOWLEDGE_OCR_MAX_PAGES` (20), `KNOWLEDGE_OCR_MODEL` (defaults to `AI_MODEL`), `KNOWLEDGE_OCR_EFFORT`
(low).

### Visibility

Each document has a `visibility`:

- `internal`: staff only. **The default for new documents**, as in ShahAgent-BE, so nothing reaches
  customers until someone chooses that ("Staff only" in the staff app).
- `customer_safe`: the AI may use it when answering customers ("AI can use with customers").
- `public`: accepted by the API for parity with ShahAgent-BE and a future publishing feature, but
  today it behaves exactly like `customer_safe`. The staff app offers it only for documents that
  already have it.

The customer-facing AI only searches `customer_safe` and `public` documents. Staff search
everything; `GET /api/knowledge/search?audience=customer` shows what customers' AI would find.
Change it, the title or the tags with `PATCH /api/knowledge/documents/{id}`; visibility applies at
once. Existing documents kept their visibility when the default changed (migration 0007).

### Restricted documents

An internal document can also be restricted to chosen **custom roles** and/or chosen **team
members** (both optional), like restricted files in ShahAgent-BE:

- `PUT /api/knowledge/documents/{id}/access` with `{"restricted": true, "role_ids": [...],
  "user_ids": [...]}` (needs `knowledge.manage`); `{"restricted": false}` lifts it.
  `GET .../access` shows the grants, `GET /api/knowledge/access-subjects` lists the roles and members
  to choose from. In the staff app: "Restrict access" in a staff-only document's edit popover.
- A restricted document is readable by its uploader, anyone with `knowledge.manage` (owners,
  admins, custom roles carrying it) and the members granted access, by name or through an active
  custom role. Restricted with no roles or members: uploader and knowledge managers only.
- Everyone else doesn't see it anywhere: not in the list, search, retrieval-log results or
  evaluation questions, and `GET .../access` answers 404.
- Only internal documents can be restricted, and a restricted one can't be made customer-facing
  (422), so the customer AI never searches one. Searches with no staff member behind them
  (customers, background work) skip restricted documents.
- Taking a role from a member, deactivating it or deleting it takes the access away at once.

Grants live in one generic table (`access_grants`: resource type and id, role or user) in the roles
module, so AI tools and modules can be restricted the same way later.

### Knowledge search

Search is hybrid: Postgres full-text search for keywords plus pgvector similarity over
[Voyage AI](https://docs.voyageai.com/) embeddings (`VOYAGE_API_KEY`, `EMBEDDING_MODEL`, default
`voyage-4`). The two result lists are merged with reciprocal rank fusion. Without a key, search is
keyword-only. `EMBEDDING_DIMENSIONS` (default 1024) is fixed when the table is created, so changing
it means a migration and re-embedding.

Keywords work for Azerbaijani and Turkish word forms (`terms.py`): each word is stored as itself,
without diacritics (qiymət → qiymet) and as a light stem (qiymətlərimizdən → qiymet), and queries go
through the same steps. So "qiymetler" finds "qiymətlərimizdən". The document title and section
path are part of every chunk's keyword vector and rank higher than body text.

When a document is reindexed, chunks whose text, section and title didn't change keep their
vectors, so reprocessing only pays for what changed. A new title is applied to keyword search at
once and queues a re-embed.

### From candidates to what the AI reads

1. **Several phrasings.** The agent's `search_knowledge_base` tool takes 1 to 3 phrasings of one
   question (the customer's words, the terms a document would use, another language). Each one is
   searched, and all result lists are fused. The search endpoint does the same with a repeated `q`.
2. **Reranking.** With `VOYAGE_API_KEY` set, a Voyage reranker (`KNOWLEDGE_RERANK_MODEL`, default
   `rerank-3`) scores the top candidates (`KNOWLEDGE_RERANK_CANDIDATES`, 20) against each phrasing
   and keeps the best score. Candidates below `KNOWLEDGE_RERANK_MIN_SCORE` (0.25) are dropped, so an
   unanswerable question returns nothing instead of loosely related text. Voyage publishes no
   recommended cut-off, so tune it on real questions. If the reranker is off or fails, results keep
   the fusion order and the semantic similarity cut-off (`KNOWLEDGE_MIN_SIMILARITY`) applies.
3. **Shaping.** At most `KNOWLEDGE_MAX_CHUNKS_PER_DOCUMENT` (2) hits per document while other
   documents have hits; each hit is merged with `KNOWLEDGE_NEIGHBOR_CHUNKS` (1) chunk on either side,
   nearby hits become one passage, and the overlap between chunks is removed. Passages are cut to
   `KNOWLEDGE_CONTEXT_CHARS` (6000) in total. Each passage carries its document, section and pages.
4. **Retrieval log.** Every search (the AI's and staff tests) is logged with its phrasings, each
   stage's time and counts, and the results: `GET /api/knowledge/retrieval-logs` (filter by
   `source` or `conversation_id`), and "Recent searches" on the staff knowledge page. Entries are
   kept for `KNOWLEDGE_RETRIEVAL_LOG_DAYS` (30).

The database connection is released before the rerank call: candidates and their neighbours are
loaded first, then the session commits.

### Contextual retrieval

An option per workspace (`PATCH /api/knowledge/settings` with `contextual_retrieval`, or the toggle
on the staff knowledge page). Before a chunk is embedded, a small Claude model
(`KNOWLEDGE_CONTEXT_MODEL`, default `claude-haiku-5-5`, effort `KNOWLEDGE_CONTEXT_EFFORT` low) reads
the whole document and writes a sentence or two saying what the chunk is about, so "Dogs: 40 AZN per
dose" can be found by "rabies vaccine price" (`app/features/knowledge/context.py`).

- The context goes into the embedding input and the keyword vector. The chunk text the AI reads
  is unchanged.
- The document is sent as a prompt-cached system block. The first chunk goes alone to write the
  cache; the rest run `KNOWLEDGE_CONTEXT_CONCURRENCY` (4) at a time and read it. Documents longer
  than `KNOWLEDGE_CONTEXT_DOCUMENT_CHARS` (200 000) are cut for this step.
- It counts against the workspace's monthly AI limits (purpose `knowledge_context`, cache reads
  and writes weighted as billed, batches at half). With a limit reached, chunks are indexed without context and `error`
  says so.
- Contexts are stored with the chunks and reused on reindex while the chunk and the model are
  unchanged. Turning the option on or off queues every document for re-indexing.
- Large jobs (`KNOWLEDGE_CONTEXT_BATCH_MIN_CHUNKS`, 20 new contexts or more) go through the
  [Message Batches API](https://docs.claude.com/en/docs/build-with-claude/batch-processing): half
  the price, no load on the live rate limits, usually done within the hour. The document is indexed
  at once without context, so it is searchable meanwhile; a follow-up job checks the batch every
  `KNOWLEDGE_CONTEXT_BATCH_POLL_SECONDS` (120) without using up retry attempts, then indexes again
  with the contexts. Requests the batch failed on are written live. The document is cached for an
  hour in batches, since they can run that long. `0` turns batches off.

### AI usage beyond Claude

`GET /api/ai/usage` also returns `provider_usage`: this month's Voyage embedding and rerank tokens,
requests and cost, per purpose and model (document indexing, search queries, reranking). They are
shown on the AI page and don't count against the AI limits.

### Automatic re-indexing

Each document records what its index was built with: `index_version`, `embedding_model` and
`context_model`. When the worker starts, it queues every ready document whose index is out of date:
an older `INDEX_VERSION` (in `ingestion.py`, raised when parsing or chunking changes), a different
`EMBEDDING_MODEL`, or a contextual-retrieval setting or `KNOWLEDGE_CONTEXT_MODEL` that changed. So a
model change is picked up on the next deploy. Unchanged chunks keep their vectors, so re-indexing
only pays for what differs. After migration 0005 every document is re-indexed once this way.

### Evaluation sets

Staff save questions with what should happen (`POST /api/knowledge/evals`, edit with `PATCH`):

- **Answerable**: the document that should answer it, and optionally the facts a correct answer
  states ("Rabies vaccine costs 40 AZN").
- **Unanswerable**: no document. Search should return nothing and the AI should say it doesn't
  know. These keep the checks and the tuning honest.
- **From real traffic**: pass `retrieval_log_id` instead of a question, or use "Save as quality
  check" on a recent search in the staff app, to turn what customers actually asked into a check.

`POST /api/knowledge/evals/run` runs them all (as `customer` by default; not written to the
retrieval log):

- `mode: "retrieval"`: hit@1, hit@k and MRR over answerable questions, `no_answer_rate` over
  unanswerable ones, and `score` (their average).
- `mode: "answer"`: the customer AI also answers each question (knowledge tool only, nothing saved
  or sent), and Claude (`KNOWLEDGE_EVAL_JUDGE_MODEL`, default `AI_MODEL`) grades it against the
  expected facts with a JSON-schema result. Reports `answer_pass_rate` and `fact_recall`. Counts against
  the AI limits (409 once one is reached), at most 50 questions.

`tests/test_knowledge_quality.py` runs a small EN/AZ dataset through the same endpoint on every
test run.

### Tuning the relevance cut-off

`POST /api/knowledge/evals/tune` searches every question once without a cut-off and works out the
metrics for cut-offs from 0 to 0.7. Results are sorted by score, so a higher cut-off keeps a prefix
of the same list and needs no new searches. It recommends the best `score` (the stricter value on a
tie) and warns about too few questions (`few_cases`, under 10) or no unanswerable ones
(`no_unanswerable`: then nothing argues for a lower cut-off). `PATCH /api/knowledge/settings
{"rerank_min_score": 0.4}` applies it to the workspace (`null` returns to
`KNOWLEDGE_RERANK_MIN_SCORE`); the staff page has a button for it. Needs the reranker. Chunk size
and other ingestion settings need a re-index per value, so they aren't tuned this way.

### Permissions by module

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
    tenancy.py            automatic workspace isolation (see below)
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
- Monthly AI limits per workspace, in tokens and/or USD (see "AI usage, cost and limits"). Once one
  is reached, the AI stops replying and posts an internal note naming that limit.
- Each widget session creates a new contact. The email a visitor types is saved but marked
  unverified, and it is never used to attach them to an existing customer. Staff can merge
  contacts. Linking returning visitors automatically needs email verification first (not ported yet).
- The session token is only sent in the `Authorization` header. To open the SSE stream, the widget
  exchanges it for a 60-second, single-use ticket (`POST /api/public/widget/session/stream-ticket`)
  and passes that in the URL, so the long-lived token never lands in server logs.

## How the agent works

When a customer message arrives, a background task runs `agent.respond`:

- It skips the reply if AI is disabled for the workspace, muted for the conversation, the
  latest customer message already has a reply, or a monthly AI limit is reached.
  A per-conversation lock stops double replies.
- It holds no database connection while the model is generating: it reads what it needs in one
  short session, each tool opens its own, and the result is saved in another. If staff take over
  during generation, the AI's reply is discarded.
- It maps history to model turns. Staff messages are labelled `[Staff]`. Internal notes and
  system messages are never sent to the model.
- The loop is a LangGraph graph (`app/features/ai/graph.py`): model → tools → model until the
  model answers, refuses or reaches `AI_MAX_TOOL_ITERATIONS`. Tools run through `execute_tool`, so
  the pre-tool hooks apply to every call. With Claude it uses strict tool schemas, `effort`,
  prompt caching and server-side refusal fallback; other providers get what they support (below).
- It saves the reply, pushes it over SSE to the widget and the inbox, and records an `AiRun`
  with provider, model, tokens, cost, duration, timed steps, tool calls and errors
  (`GET /api/ai/conversations/{id}/runs`).
- If the model refuses, the conversation goes to a human instead of leaving the customer with no
  reply.

### Model providers

Every model call (agent, drafts, eval judge, contextual retrieval, scanned pages) goes through
`app/features/ai/llm.py`, built on LangChain. Claude is the default and always available. OpenAI,
DeepSeek and Gemini are offered when their package is installed and their key is set:

```powershell
uv sync --group providers      # langchain-openai, langchain-deepseek, langchain-google-genai
```

Set `OPENAI_API_KEY`, `DEEPSEEK_API_KEY` and/or `GOOGLE_API_KEY` in `.env`. `AI_PROVIDER` (default
`anthropic`) is the server default. A workspace picks its own with `PATCH /api/ai/settings
{"provider": "openai", "model": "..."}` (a model is required for a non-default provider; 422 when
the provider isn't available here). `GET /api/ai/settings` lists the available `providers`; the AI
page has a picker. The token limit weights cached tokens the way each provider bills them (below).

| | Claude | OpenAI | DeepSeek | Gemini |
|---|---|---|---|---|
| Effort | ✓ | ✓ (reasoning effort) | | ✓ (thinking level) |
| Strict tool schemas | ✓ | ✓ | | converted (`anyOf` nullables) |
| Prompt caching | explicit | automatic | automatic | implicit |
| Refusal fallback | ✓ | | | |
| Scanned PDF pages | ✓ | ✓ | skipped, `error` says why | ✓ |
| Eval judge (structured output) | ✓ | ✓ | | ✓ |
| Context batches (half price) | ✓ | live calls | live calls | live calls |

LangSmith tracing stays off unless `LANGSMITH_TRACING_ENABLED=true`, because it sends
conversations to an outside service.

### Refund approval

A refund above `AI_REFUND_AUTO_LIMIT` waits for a team member instead of going to a human:

1. The AI writes a holding reply in the customer's language, and the graph pauses with
   LangGraph's `interrupt()`. The run is `awaiting_approval`, and the inbox shows an Approve /
   Decline card (an internal note with `meta.event = refund_approval`).
2. `POST /api/ai/runs/{run_id}/approval {"approve": true, "note": "..."}` (needs `refunds.approve`)
   resumes the run: an approved refund is filed, and the AI tells the customer either way. A second
   decision gets 409; another workspace's run 404.
3. After `AI_APPROVAL_TTL_HOURS` (48) the approval expires: the maintenance worker (every
   `AI_MAINTENANCE_INTERVAL_SECONDS`, 900) hands the conversation to a human and closes the card. A
   decision attempt after that, or before the worker gets to it, gets 409 and does the same.

The paused state is saved in two tenant-owned tables (`app/features/ai/checkpoints.py`) and deleted
once the run finishes. A resumed run continues from where it paused, so it doesn't see customer
messages sent while it waited. `AI_REFUND_APPROVALS=false` restores the old handoff.

To add a tool, write a handler in `app/features/ai/tools.py` and register it in `TOOLS`
with its `audiences` (`customer`, `staff`) and, for staff runs, the `permissions` a team member
needs (the `add-ai-tool` Claude skill walks through it).

### Drafting with AI (staff)

`POST /api/ai/conversations/{id}/draft` (needs `ai.draft` and `conversations.read`, body
`{"instruction": "offer Saturday at 10:00"}`, optional) has Claude write the next message for the
team member to edit and send. In the staff app: "✨ Draft with AI" above the reply box.

- The draft **acts as the team member**. It is offered only the staff tools they hold the
  permissions for (today `search_knowledge_base` with `knowledge.read`, and `get_customer_history`
  with `contacts.read` + `conversations.read`). The `tool_access` pre-tool hook refuses anything
  else, so a model that calls another tool gets a permission error.
- Knowledge search reads what that member may read, staff-only and restricted documents included.
  The response lists the documents used with their visibility, and the staff app warns when a
  staff-only one was used.
- Nothing is posted. The run is recorded with purpose `draft` and `acting_user_id`, and counts
  against the monthly limits (409 naming the limit once one is reached).
- Customer replies are unchanged: no team member is behind them, so they get the customer tools
  only.

### AI tool access

`PUT /api/ai/tools/{name}/access` (needs `ai.manage`) limits a staff tool to chosen custom roles
and/or members, with `{"restricted": true, "role_ids": [...], "user_ids": [...]}`. `GET /api/ai/tools`
lists every tool with who it is for, the permissions it needs, its rule, its `source` (`builtin`,
`mcp`, `api`) and whether it only reads (`read_only`). In the staff app: Tools page, "Built-in" tab.

### Workspace tools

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

### Subagents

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

### Workflows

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
  A run an API key started acts as that key instead (see "API keys and the public API" below).
- Each AI step is an ordinary AI run (purpose `workflow`, `workflow_run_id` set), so it counts against
  the monthly limits and shows on the AI usage page; a reached limit fails the step.
- `POST /api/workflows/runs/{id}/cancel` cancels a queued run at once and stops a running one before
  its next step. `max_run_seconds` (default 600) is checked between steps.
- Runs are never retried: tools can change data, so a run left `running` by a crashed worker is
  marked failed ("interrupted") after `WORKFLOW_RUN_LEASE_SECONDS` (1800). Runs are deleted after
  `WORKFLOW_RUN_DAYS` (90). `WORKFLOW_WORKER_ENABLED=false` turns the worker off in that process
  (tests do this and run queued runs with `worker.drain()`); it polls every
  `WORKFLOW_WORKER_POLL_SECONDS` (2) and wakes at once when a run is queued in the same process.

### API keys and the public API

A company's own systems (CRM, shop, ERP) start workflows with a **workspace API key** and get the
result back (`app/features/api_keys`). Staff page: API keys (Setup, Webhook and Usage tabs). Managing
keys needs `api_keys.manage`, which only owners and admins hold.

**Keys**

- `POST /api/api-keys` creates one and returns the key (`sa_...`) **once**. Only its SHA-256 hash and
  its first characters (`prefix`) are stored. `GET`, `PATCH /{id}` as usual.
- A key acts on its own, like a service account: it keeps working when the member who made it leaves.
  - **Scope:** `all_workflows`, or a list of `workflow_ids`.
  - **Permissions:** chosen from `knowledge.read`, `contacts.read` and `conversations.read` (the ones
    tools check), and only those the creator holds (422 otherwise). Workspace MCP and API tools and
    subagents need no permission.
  - It has no person behind it, so its runs never read restricted documents or get restricted tools.
- `rate_limit_per_minute` (default `API_KEY_RATE_LIMIT_PER_MINUTE`, 60) and an optional `expires_at`.
- `POST /{id}/revoke` stops a key at once. Its next call gets 401, and its runs still waiting fail when
  the worker reaches them. A revoked key can be deleted (`DELETE /{id}`; an active one gets 409).
- A key works only on `/api/v1`. Staff endpoints reject it, and `/api/v1` rejects staff tokens.

**Public API** (`Authorization: Bearer sa_...`):

| Call | What it does |
|---|---|
| `GET /api/v1/workflows` | the active workflows this key may start, with the JSON Schema of their input |
| `POST /api/v1/workflows/{slug}/runs` | start one: `{"input": {...}, "wait": 20}` |
| `GET /api/v1/runs/{id}` | status, output and step results of a run this key started |
| `POST /api/v1/runs/{id}/cancel` | cancel it (queued: at once; running: before its next step) |

```bash
curl -X POST http://localhost:8000/api/v1/workflows/order-triage/runs \
  -H "Authorization: Bearer sa_..." -H "Content-Type: application/json" \
  -H "Idempotency-Key: order-A-1" \
  -d '{"input": {"order_id": "A-1", "message": "Where is my order?"}, "wait": 20}'
```

- `wait` (0–30 s): the answer is **200** with the finished run, or **202** with the run as it is
  (`queued` or `running`) to poll at `GET /api/v1/runs/{id}`. The server holds no database connection
  while it waits.
- `Idempotency-Key`: a retry with the same value returns the run the first call started instead of
  starting another.
- **Errors:**
  - **401:** a missing, unknown, revoked or expired key (the same answer for each).
  - **404:** an unknown slug, a workflow outside the key's scope, or another key's run.
  - **409:** the workflow is turned off.
  - **422:** input that doesn't match its fields.
  - **429:** over the rate limit, or more than `API_KEY_MAX_WAITING_RUNS` (50) of the key's runs
    waiting; both come with `Retry-After`.
- A run's answer has its id, workflow slug, status, input, output, error, times and each step's key,
  status and error. Tool calls and AI run ids stay internal. Staff see the run on the Workflows page,
  started by 🔑 the key, and its AI steps count against the monthly limits as usual.

**Webhooks**

Set `webhook_url` on a key (`PATCH /api/api-keys/{id}`, https and a public address, checked by the
outbound guard). The first time, the answer includes `webhook_secret` (`whsec_...`), shown once.
`POST /{id}/webhook/rotate-secret` makes a new one. `SECRETS_ENCRYPTION_KEY` must be set: the secret
is stored encrypted, because it is needed to sign.

When a run the key started finishes (completed, failed or cancelled), a `workflow_run.finished` event
is written in the same transaction and POSTed to the URL:

```json
{"id": "<delivery id>", "event": "workflow_run.finished", "created_at": "...", "data": {"id": "<run id>", "status": "completed", "output": ...}}
```

Headers: `X-ShahAgent-Event`, `X-ShahAgent-Delivery` and `X-ShahAgent-Signature: t=<unix time>,v1=<hex>`,
where `v1` is HMAC-SHA256 over `"<t>.<raw body>"` with the secret. Check it like this, and reject a
`t` older than five minutes:

```python
import hashlib, hmac, time


def verify(secret: str, body: bytes, header: str) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(parts["v1"], expected) and time.time() - int(parts["t"]) < 300
```

- **Delivery:** a 2xx answer delivers the event.
  - Anything else is retried after 30 s, 2 min, 10 min and 1 h (5 attempts), then marked `failed`.
  - Staff see the deliveries (`GET /{id}/webhook/deliveries`) and can send one again
    (`POST /api/api-keys/deliveries/{id}/retry`).
  - `POST /{id}/webhook/test` sends a signed `ping` now.
- A worker in the API process (`app/features/api_keys/worker.py`) sends them. It claims due
  deliveries with `FOR UPDATE SKIP LOCKED`, so several processes can share them.
- **Settings:**
  - `WEBHOOK_WORKER_ENABLED` (tests turn it off and call `worker.drain()`)
  - `WEBHOOK_WORKER_POLL_SECONDS` (5)
  - `WEBHOOK_TIMEOUT_SECONDS` (10)
  - `WEBHOOK_DELIVERY_DAYS` (30, then deleted)

**Limits:**
- Rate limits are counted per process, like the widget limits. Move them to Redis to run several
  workers.
- Restricted documents and tools can't be granted to a key yet.

### Tool errors, identity checks and refunds

- Tool failures go back to Claude as JSON: `error_category` (`transient`, `validation`,
  `business`, `permission`), `is_retryable`, a message and an optional `customer_message`.
  A transient database error is retried once inside the tool before it is reported.
- `PRE_TOOL_HOOKS` run before every tool call and enforce rules in code, not in the prompt:
  - `require_verified_customer`: `request_refund` is blocked until `verify_customer` has passed in
    this conversation.
  - `refund_limit`: refunds above `AI_REFUND_AUTO_LIMIT` (default 100) are not filed by the AI.
    They wait for staff approval (above), or with `AI_REFUND_APPROVALS=false` the conversation goes
    to a human with a structured note (reason, request, verified or not, next step).
- `verify_customer` needs both the email and the phone on file to match. Email alone isn't enough,
  because the widget links visitors to a contact by the email they type. Details the AI saved from
  the chat are marked `unverified_fields` on the contact and never count, and the AI can't replace
  an email or phone already on file. After `AI_MAX_VERIFICATION_ATTEMPTS` (default 3) failures,
  the check is refused.
- Verification, failed checks, refund requests and handoffs are stored as internal notes with
  `meta.event`, so staff see them in the inbox and they carry over between replies.

## AI usage, cost and limits

Every AI call is stored as an `AiRun`: reply, draft, subagent call, workflow step, scanned-page reading,
contextual retrieval or quality check.

- **Tokens.** Raw counts (input, output, cache reads, cache writes) plus `billed_tokens`: output plus
  input weighted the way the provider bills cache reads and writes (Claude: reads 0.1×, writes 1.25×,
  or 2× for the 1-hour cache; OpenAI and DeepSeek: reads 0.1×; Gemini: reads 0.25×), halved for
  batches. The token limit counts `billed_tokens` (migration 0015 set old runs to input + output).
- **Cost.** `AI_MODEL_PRICES` is JSON in `.env`, USD per million tokens per `provider:model`:
  `{"anthropic:claude-opus-5-5": {"input": 5, "output": 25}, "voyage:voyage-4": {"input": 0.06}}`.
  `cache_read` and `cache_write` prices are optional (the cache weights apply to the input price).
  No prices are built in. A model without a price has no cost and is listed in `unpriced_models`.
- **Limits.** Each workspace has a monthly token limit (`AI_DEFAULT_MONTHLY_TOKEN_LIMIT`) and can set
  a USD limit (`monthly_cost_limit_usd`, default `AI_DEFAULT_MONTHLY_COST_LIMIT_USD`, none). Whichever
  is reached first stops replies, drafts, scanned pages, contexts and quality checks. A USD limit
  needs a price for the workspace's model (422 otherwise).
- **`GET /api/ai/usage`** returns the totals, `limited_by`, `near_limit` (80% of a limit), and this
  month `by_purpose`, `by_model` and `daily`. The AI page shows them with a chart and a banner.
- **Timing.** Each run stores `duration_ms`, `model_calls`, `finish` (the last finish reason) and
  `steps`: every model call (time, finish, tokens), tool (time, ok, error category) and approval
  wait. The inbox run log shows them. After `AI_RUN_DETAIL_DAYS` (90) the maintenance worker clears
  steps and tool details; totals stay.

### Logs

Every log line carries the request, workspace and run it belongs to (`app/core/observability.py`).
Responses carry `X-Request-Id` (the caller's, or a new one). `LOG_FORMAT=json` writes one JSON object
per line for a log collector; `text` (default) appends the IDs. `LOG_LEVEL` sets the level. Logs hold
IDs and error types, never message text.

### Tracing (OpenTelemetry)

Off by default. To turn it on:

```powershell
uv sync --group observability
```

Then set `OTEL_EXPORTER_OTLP_ENDPOINT` (OTLP over HTTP, for example `http://localhost:4318` for a
local Jaeger, or a self-hosted Langfuse's OTLP endpoint) and optionally `OTEL_SERVICE_NAME`.
Requests, SQL and outgoing HTTP are traced, plus a span per agent run (`invoke_agent`), model call
(GenAI conventions: provider, model, tokens including cache, finish reason), tool call, knowledge
search and ingestion job, each with `tenant.id` and `ai.run_id`.

Prompts, replies and tool arguments stay out of traces unless `OTEL_CAPTURE_CONTENT=true`. That sends
customer conversations to the tracing backend, so only point it at one you run yourself.

### Metrics (Prometheus)

`METRICS_ENABLED=true` (with the observability group installed) serves `GET /metrics`. Set
`METRICS_TOKEN` and scrape with `Authorization: Bearer <token>`. It has runs, tokens by kind, cost,
run and model-call durations, tool calls by outcome, knowledge search time, and waiting ingestion
jobs and refund approvals. No metric has a workspace label.

### Local observability stack

`docker-compose.yml` has an optional `observability` profile with Jaeger, Prometheus and Grafana for
the API running on your machine (`observability/` holds their config):

```powershell
uv sync --all-groups                               # includes the observability group
docker compose --profile observability up -d       # docker compose up -d db still starts only the database
```

Add to `.env`, then restart the API (`--reload` doesn't re-read `.env`):

```
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
METRICS_ENABLED=true
METRICS_TOKEN=<a long random string>
```

| Tool | URL | What it shows |
|---|---|---|
| Jaeger | http://localhost:16686 | Traces: requests, SQL, `invoke_agent` → `chat <model>` / `execute_tool <name>`. Kept in memory only |
| Prometheus | http://localhost:9090 | Raw metrics; `/targets` shows whether the scrape works, `/alerts` the rules in `observability/alerts.yml` |
| Grafana | http://localhost:3300 | "shahagent-py: AI overview" dashboard (cost, runs, tokens, model and tool times, queues); Jaeger is also a data source |

- Prometheus reads `METRICS_TOKEN` from `.env` through Compose, so the token isn't in any committed
  file. After changing it, run `docker compose --profile observability up -d --force-recreate prometheus`.
- It scrapes `host.docker.internal:8000`, so the API must listen on port 8000.
- Grafana allows anonymous admin access and every port is bound to `127.0.0.1`. This setup is for
  local development; in production use your own Prometheus, Grafana and alert routing.

## Differences from the .NET app

| .NET ShahAgent-BE | This port |
|---|---|
| A separate database per tenant | One shared database, filtered automatically by `tenant_id` |
| Qdrant vectors + BM25 | pgvector + Postgres full-text search in the main database, so the tenant filter covers vectors too |
| Redis pub/sub, locks, Quartz jobs | In-process SSE, locks, rate limits and FastAPI background tasks (fine for one worker; move to Redis + a job queue to scale) |
| EF migrations | Alembic migrations, applied on startup or as a deploy step |
| About 50 modules | Core only: auth, workspaces, contacts, conversations, AI, KB, web widget |

Next modules to port, in a sensible order: WhatsApp/Telegram/Instagram channels (they call the
same `add_message` + `agent.respond` path), the follow-up automation worker, tasks, then
calendar/consultations.
