"""DTOs shared by several slices. Slice-only requests and responses live in their slice."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.features.ai.llm import available_providers


class AiSettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    assistant_name: str
    system_prompt: str
    provider: str | None  # null: the server's default provider
    model: str | None
    effort: str | None
    monthly_token_limit: int | None
    monthly_cost_limit_usd: Decimal | None = None  # null: AI_DEFAULT_MONTHLY_COST_LIMIT_USD
    # Model providers this server can use (their package and API key are set up).
    providers: list[str] = Field(default_factory=available_providers)
