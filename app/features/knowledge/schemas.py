"""DTOs shared by several slices. Slice-only requests and responses live in their slice."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

# Who a document's answers may reach: internal = staff only; customer_safe = the AI may use it with
# customers; public = may also be published as is. The customer AI searches customer_safe + public.
VisibilityValue = Literal["internal", "customer_safe", "public"]


class KnowledgeDocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    source_filename: str | None
    mime_type: str
    tags: list
    visibility: VisibilityValue = "customer_safe"
    # uploaded → processing → ready, or failed. New uploads start as "uploaded" and are indexed
    # in the background; poll GET /knowledge/documents until they are ready.
    status: str
    # Why indexing failed, or a warning when it succeeded only partly (e.g. keyword-only).
    error: str | None = None
    size_bytes: int = 0
    char_count: int
    created_at: datetime
    updated_at: datetime | None = None
    indexed_at: datetime | None = None
    # Whether the original file is stored, so the document can be reprocessed.
    can_reprocess: bool = False
