from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_parse_none_str="none")

    app_name: str = "ShahAgent"
    # Logs: text (default) or json (one object per line), with request, workspace and run IDs.
    log_format: str = "text"
    log_level: str = "INFO"
    # OpenTelemetry (app/core/tracing.py): traces go to this OTLP/HTTP endpoint when it is set and
    # the observability group is installed. Content capture sends prompts and replies there too.
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "shahagent-py"
    otel_capture_content: bool = False
    # PostgreSQL with the pgvector extension (docker compose up -d db starts one locally).
    database_url: str = "postgresql+asyncpg://shahagent:shahagent@localhost:5432/shahagent"
    # Apply Alembic migrations on startup. Turn off when a deploy step runs `alembic upgrade head`.
    db_auto_migrate: bool = True

    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    widget_session_hours: int = 72
    cors_origins: str = "*"

    anthropic_api_key: str | None = None
    # Provider of model ids given without a "provider:" prefix (app/features/ai/llm.py).
    ai_provider: str = "anthropic"
    # Other model providers, each available once its key is set (and `uv sync --group providers`).
    openai_api_key: str | None = None
    deepseek_api_key: str | None = None
    google_api_key: str | None = None
    # LangSmith tracing sends prompts and replies to an outside service: off unless turned on here.
    langsmith_tracing_enabled: bool = False
    ai_model: str = "claude-opus-5-5"
    ai_effort: str = "medium"  # low | medium | high | xhigh | max
    ai_max_tokens: int = 16000
    ai_max_tool_iterations: int = 8
    ai_history_messages: int = 40
    ai_refusal_fallback: bool = True
    # The AI may file refund requests up to this amount. Larger ones wait for a team member with
    # refunds.approve (the run pauses), or with approvals off go straight to a human.
    ai_refund_auto_limit: float = 100.0
    ai_refund_approvals: bool = True
    # A refund approval not decided within this many hours goes to a human instead.
    ai_approval_ttl_hours: int = 48
    # Maintenance worker (app/features/ai/worker.py): expires overdue refund approvals and clears
    # the step and tool details of runs older than AI_RUN_DETAIL_DAYS (totals are kept).
    ai_maintenance_worker_enabled: bool = True
    ai_maintenance_interval_seconds: float = 900
    ai_run_detail_days: int = 90
    # Prometheus metrics on GET /metrics (needs the observability group). With METRICS_TOKEN set,
    # scrapers must send "Authorization: Bearer <token>".
    metrics_enabled: bool = False
    metrics_token: str | None = None
    # Failed identity checks allowed per conversation before the AI hands off to a human.
    ai_max_verification_attempts: int = 3
    # Per-workspace monthly cap in billed tokens (output + input weighted for caching, see
    # llm.billed_tokens) when the workspace sets none. "none" in .env = no cap.
    ai_default_monthly_token_limit: int | None = 5_000_000
    # Per-workspace monthly cap in USD when the workspace sets none (default: no money cap).
    # Whichever limit is reached first stops the AI.
    ai_default_monthly_cost_limit_usd: float | None = None
    # USD per million tokens, keyed "provider:model" (JSON in .env), e.g.
    # {"anthropic:claude-opus-5-5": {"input": 5, "output": 25}, "voyage:voyage-4": {"input": 0.06}}.
    # cache_read / cache_write prices are optional. Models without a price have no cost.
    ai_model_prices: dict[str, dict[str, float]] = {}

    # Public widget abuse limits
    widget_sessions_per_ip_per_hour: int = 20
    widget_messages_per_session_per_minute: int = 10
    widget_messages_per_ip_per_minute: int = 30
    widget_stream_ticket_seconds: int = 60

    # Uploaded files (knowledge documents). A local folder for now; keep it out of git.
    storage_dir: str = "./storage"

    # Credentials workspaces store for their MCP servers and APIs are encrypted with this Fernet
    # key (app/core/secrets.py). Make one with:
    #   uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    # Without it, credentials can't be saved. Changing it makes saved credentials unreadable.
    secrets_encryption_key: str | None = None
    # Calls to workspace MCP servers and APIs (app/core/outbound.py) go to public HTTPS hosts only.
    # True also allows http:// and private addresses: for local development, never in production.
    outbound_allow_private: bool = False
    outbound_timeout_seconds: float = 20.0
    outbound_max_response_bytes: int = 2_000_000
    outbound_max_redirects: int = 3
    # Where browsers reach this API. MCP OAuth sign-in sends vendors back to
    # {public_api_url}/api/tools/mcp-oauth/callback, which must be registered with them as is.
    public_api_url: str = "http://localhost:8000"
    # OAuth apps of this deployment for MCP vendors without automatic client registration, by key
    # (app/features/mcp_connectors/catalog.py), e.g. {"google": {"client_id": "...", "client_secret": "..."}}.
    # Secret: set it in .env only.
    mcp_oauth_platform_clients: dict[str, dict[str, str]] = {}

    # Workflow runs are queued and run by a background worker inside the API process.
    workflow_worker_enabled: bool = True
    workflow_worker_poll_seconds: float = 2.0
    # A run still "running" after this long is assumed abandoned (crashed worker) and marked failed.
    # It is never run again: its tools may already have changed data.
    workflow_run_lease_seconds: int = 1800
    workflow_run_days: int = 90  # runs older than this are deleted

    # Workspace API keys (/api/v1): requests per key per minute (a key can set its own), and how many
    # of a key's runs may wait in the queue at once.
    api_key_rate_limit_per_minute: int = 60
    api_key_max_waiting_runs: int = 50
    # Webhooks of API keys are sent by a background worker inside the API process.
    webhook_worker_enabled: bool = True
    webhook_worker_poll_seconds: float = 5.0
    webhook_timeout_seconds: float = 10.0
    webhook_delivery_days: int = 30  # deliveries older than this are deleted

    # Knowledge ingestion runs in a background worker inside the API process.
    knowledge_worker_enabled: bool = True
    knowledge_worker_poll_seconds: float = 2.0
    knowledge_ingestion_max_attempts: int = 3
    knowledge_ingestion_backoff_seconds: int = 15  # doubles per attempt
    knowledge_ingestion_backoff_max_seconds: int = 300
    # A job still "processing" after this long is assumed abandoned (crashed worker) and retried.
    knowledge_ingestion_lease_seconds: int = 600

    # Chunk size and overlap in characters. Chunks follow headings and keep whole sentences.
    knowledge_chunk_chars: int = 1200
    knowledge_chunk_overlap: int = 150
    knowledge_top_k: int = 5

    # Scanned PDF pages (images without a text layer) are read by Claude, billed to the
    # workspace's AI budget. The model defaults to ai_model.
    knowledge_ocr_enabled: bool = True
    knowledge_ocr_max_pages: int = 20
    knowledge_ocr_model: str | None = None
    knowledge_ocr_effort: str = "low"

    # Contextual retrieval (a per-workspace switch): a small model writes a sentence of context
    # per chunk before embedding. Billed to the workspace's AI budget. Documents longer than
    # knowledge_context_document_chars are cut for this step (keeps prompts under 100K tokens).
    knowledge_context_model: str = "claude-haiku-5-5"
    knowledge_context_effort: str = "low"
    knowledge_context_concurrency: int = 4
    knowledge_context_document_chars: int = 200_000
    # Documents needing at least this many new contexts get them from a Message Batch (half the
    # price, usually done within the hour): the document is indexed at once without context and
    # re-indexed with it when the batch ends, polled every ..._poll_seconds. 0 turns batches off.
    knowledge_context_batch_min_chunks: int = 20
    knowledge_context_batch_poll_seconds: int = 120

    # Answer-level evaluations: the customer AI answers each saved question and Claude grades the
    # answer against its expected facts (billed to the workspace's AI budget).
    knowledge_eval_judge_model: str | None = None  # defaults to ai_model
    knowledge_eval_judge_effort: str = "low"
    knowledge_eval_concurrency: int = 4

    # Embeddings for semantic knowledge search (Voyage AI). Without a key, search is keyword-only.
    voyage_api_key: str | None = None
    embedding_model: str = "voyage-4"
    # Fixed when the table is created: changing it needs a migration and re-embedding every chunk.
    embedding_dimensions: int = 1024
    # Without a reranker, semantic hits below this cosine similarity are dropped, so unrelated
    # questions return nothing. With one, the rerank score threshold below does that job instead.
    knowledge_min_similarity: float = 0.3

    # Reranking (Voyage, same key). Candidates scoring below the threshold count as "not relevant".
    # Voyage gives no recommended cut-off: tune it on real questions.
    knowledge_rerank_enabled: bool = True
    knowledge_rerank_model: str = "rerank-3"
    knowledge_rerank_min_score: float = 0.25
    knowledge_rerank_candidates: int = 20

    # Shaping what the AI reads: at most this many hits per document, each merged with its
    # neighbouring chunks, within a character budget. The AI may send up to max_queries phrasings.
    knowledge_max_chunks_per_document: int = 2
    knowledge_neighbor_chunks: int = 1
    knowledge_context_chars: int = 6000
    knowledge_max_queries: int = 3
    # Retrieval log entries (staff knowledge page) older than this are deleted.
    knowledge_retrieval_log_days: int = 30

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
