from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_parse_none_str="none")

    app_name: str = "ShahAgent"
    database_url: str = "sqlite+aiosqlite:///./shahagent.db"

    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    widget_session_hours: int = 72
    cors_origins: str = "*"

    anthropic_api_key: str | None = None
    ai_model: str = "claude-opus-5-5"
    ai_effort: str = "medium"  # low | medium | high | xhigh | max
    ai_max_tokens: int = 16000
    ai_max_tool_iterations: int = 8
    ai_history_messages: int = 40
    ai_refusal_fallback: bool = True
    # The AI may file refund requests up to this amount; larger ones are escalated to a human.
    ai_refund_auto_limit: float = 100.0
    # Failed identity checks allowed per conversation before the AI hands off to a human.
    ai_max_verification_attempts: int = 3
    # Per-workspace monthly cap (input + output tokens) when the workspace sets none. "none" in .env = no cap.
    ai_default_monthly_token_limit: int | None = 5_000_000

    # Public widget abuse limits
    widget_sessions_per_ip_per_hour: int = 20
    widget_messages_per_session_per_minute: int = 10
    widget_messages_per_ip_per_minute: int = 30
    widget_stream_ticket_seconds: int = 60

    knowledge_chunk_chars: int = 1200
    knowledge_chunk_overlap: int = 150
    knowledge_top_k: int = 5

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
