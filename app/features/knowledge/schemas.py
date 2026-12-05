"""DTOs shared by several slices. Slice-only requests and responses live in their slice."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class KnowledgeDocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    source_filename: str | None
    mime_type: str
    tags: list
    status: str
    char_count: int
    created_at: datetime
