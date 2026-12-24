# Logs, traces and metrics

How to see what the app and the AI are doing.

## Logs

Every log line carries the request, workspace and run it belongs to (`app/core/observability.py`).
Responses carry `X-Request-Id` (the caller's, or a new one). `LOG_FORMAT=json` writes one JSON object
per line for a log collector; `text` (default) appends the IDs. `LOG_LEVEL` sets the level. Logs hold
IDs and error types, never message text.

## Tracing (OpenTelemetry)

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

## Metrics (Prometheus)

`METRICS_ENABLED=true` (with the observability group installed) serves `GET /metrics`. Set
`METRICS_TOKEN` and scrape with `Authorization: Bearer <token>`. It has runs, tokens by kind, cost,
run and model-call durations, tool calls by outcome, knowledge search time, and waiting ingestion
jobs and refund approvals. No metric has a workspace label.

## Local observability stack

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
