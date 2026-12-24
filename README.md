# shahagent-py

An AI customer service assistant you can run yourself. It answers customers on your website from your own documents, uses tools
to get things done, and hands over to your team when a person should decide.

It has an API, a staff app and a website chat, and uses Claude by default. OpenAI, Gemini and DeepSeek work too.

```mermaid
flowchart LR
    C["Customer<br/>website chat"] <--> API["API<br/>FastAPI"]
    S["Your team<br/>staff app"] <--> API
    X["Your other systems<br/>API keys, webhooks"] <--> API
    API <--> AI["AI agent"]
    AI <--> K["Your documents"]
    AI <--> T["Tools: MCP servers,<br/>your APIs"]
```

## What it can do

- **Answer from your documents:** PDF, Word, Excel, PowerPoint, web pages and scans. You choose which ones customers may hear about.
- **Work next to your team:** a shared inbox where people can take over, write notes, or let the AI draft a reply.
- **Use tools:** connect MCP servers such as Notion or GitHub, or your own API. A new tool stays off until you publish it.
- **Ask before risky steps:** a refund above your limit waits until someone on your team approves it.
- **Run workflows:** build a job from steps and start it from your own system with an API key.
- **Keep costs in view:** see tokens and cost per company, and set a monthly limit.
- **Serve several companies:** each one works in its own workspace and can't see the others.

## Start it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), [Docker](https://docs.docker.com/get-started/get-docker/)
and an [Anthropic API key](https://platform.claude.com/).

**1. Get the code**

```powershell
git clone https://github.com/shahmarhasanli/shahagent-py.git
cd shahagent-py
uv sync
```

**2. Add your settings**

```powershell
copy .env.example .env
```

On Linux or macOS, use `cp` instead of `copy`. Open `.env` and set:

| Setting | Value |
|---|---|
| `ANTHROPIC_API_KEY` | Your API key |
| `JWT_SECRET` | A long random text. This makes one: `uv run python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `VOYAGE_API_KEY` | Optional. With a [Voyage AI](https://www.voyageai.com/) key, search also finds text by meaning, not only by words |

**3. Start the database and the API**

```powershell
docker compose up -d db
uv run uvicorn app.main:app --reload --port 8000
```

**4. Start the staff app** in a second terminal

```powershell
uv run --group frontend streamlit run frontend/app.py
```

Open http://localhost:8501.

## Your first conversation

1. **Register** in the staff app. This creates your workspace.
2. **Knowledge:** add a document or paste some text, and let the AI use it with customers. New documents are for staff only until
   you change that.
3. **Widgets:** create a website chat and open its demo page.
4. **Ask a question** as a customer. The answer appears in the chat, and the conversation in your inbox.

Every AI answer uses your API key and costs money. You can set a monthly limit on the AI page.

The API is documented at http://localhost:8000/docs, and [Setup](docs/setup.md#quick-tour) has a short tour of it.

## If something doesn't work

| Problem | What to do |
|---|---|
| The API can't connect to the database | Is Docker running? Then run `docker compose up -d db` again and wait a few seconds |
| Port 5432 is already in use | Another PostgreSQL is running. Stop it, or change the port in `docker-compose.yml` and set `DATABASE_URL` |
| The AI doesn't answer | Check `ANTHROPIC_API_KEY`, restart the API, and look at its terminal. The AI may also be muted, or its monthly limit reached |
| The AI doesn't use a document | Is its status `ready`? May the AI use it with customers? |

## Before you put it online

- Set a strong `JWT_SECRET`, and list your sites in `CORS_ORIGINS`. The default allows every site.
- Change the database password. The one in `docker-compose.yml` is for your own computer only.
- Run one API process. Rate limits and live updates are kept in memory, so they don't work across several.
- Set `SECRETS_ENCRYPTION_KEY` before you connect tools or webhooks. It encrypts their passwords and tokens.
  [Tools](docs/tools.md#workspace-tools) shows how to make one.

## More

| Document | What it covers |
|---|---|
| [Setup](docs/setup.md) | Database, migrations, staff app, a tour of the API |
| [The AI agent](docs/ai.md) | How it answers, models, approvals, limits and cost |
| [Knowledge base](docs/knowledge.md) | File types, search, who may see what, testing the answers |
| [Tools, subagents and workflows](docs/tools.md) | MCP servers, your own API, helper agents, automated jobs |
| [Public API](docs/public-api.md) | API keys and webhooks |
| [Permissions and isolation](docs/permissions.md) | Roles, and how workspaces are kept apart |
| [Logs, traces and metrics](docs/observability.md) | Jaeger, Prometheus and Grafana |
| [Architecture](docs/architecture.md) | How the code is organised, and what is still missing |

## Work on the code

```powershell
uv run pytest          # needs the database, but no API keys: the AI is faked
uv run ruff check .
```

Built with FastAPI, PostgreSQL with pgvector, LangGraph, the Claude API and Streamlit. The staff app is in English and Azerbaijani.

## Licence

[MIT](LICENSE)
