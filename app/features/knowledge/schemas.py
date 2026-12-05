"""DTOs shared by several slices. Slice-only requests and responses live in their slice."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

# Who a document's answers may reach: internal = staff only (the default for new documents);
# customer_safe = the AI may use it with customers. public currently behaves like customer_safe
# (kept for parity with ShahAgent-BE). The customer AI searches customer_safe + public.
VisibilityValue = Literal["internal", "customer_safe", "public"]


class KnowledgeDocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    source_filename: str | None
    mime_type: str
    tags: list
    visibility: VisibilityValue = "customer_safe"
    # Internal documents only: readable by the uploader, knowledge managers and those granted access.
    access_restricted: bool = False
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


class KnowledgeSettingsOut(BaseModel):
    contextual_retrieval: bool
    context_model: str  # the model that writes chunk contexts (KNOWLEDGE_CONTEXT_MODEL)
    queued_documents: int = 0  # documents queued for re-indexing by this change
    rerank_min_score: float | None = None  # the workspace's own cut-off; None uses the default
    default_rerank_min_score: float = 0.0  # KNOWLEDGE_RERANK_MIN_SCORE
    reranker_enabled: bool = False


class EvalCaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    question: str
    expected_document_id: str | None  # None: the knowledge base should have no answer
    expected_document_title: str | None = None
    expected_facts: list[str] = []
    created_at: datetime


class DocumentAccessOut(BaseModel):
    document_id: str
    restricted: bool
    role_ids: list[str] = []  # custom roles whose members may read it
    user_ids: list[str] = []  # members who may read it
