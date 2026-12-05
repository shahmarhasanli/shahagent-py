"""DTOs shared by several slices. Slice-only requests and responses live in their slice."""

from pydantic import BaseModel, ConfigDict


class AiSettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    assistant_name: str
    system_prompt: str
    model: str | None
    effort: str | None
    monthly_token_limit: int | None
