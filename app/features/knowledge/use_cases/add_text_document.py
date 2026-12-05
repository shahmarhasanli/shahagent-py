"""POST /knowledge/documents/text: add pasted text to the knowledge base (knowledge.manage).

The text is stored as a Markdown file and indexed in the background, like an upload: the
response is 202 with status "uploaded". Poll GET /knowledge/documents until it is "ready".
"""

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.knowledge import ingestion
from app.features.knowledge.dependencies import KnowledgeManagerCtx
from app.features.knowledge.schemas import KnowledgeDocumentOut, VisibilityValue

router = APIRouter()


class KnowledgeTextIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1)
    tags: list[str] = []
    visibility: VisibilityValue = "internal"  # staff only until someone lets the AI use it


@router.post("/documents/text", response_model=KnowledgeDocumentOut, status_code=status.HTTP_202_ACCEPTED)
async def create_text_document(body: KnowledgeTextIn, ctx: KnowledgeManagerCtx, db: DB):
    return await ingestion.create_document(
        db,
        title=body.title,
        data=body.content.encode("utf-8"),
        filename="content.md",
        mime_type="text/markdown",
        tags=body.tags,
        source_filename=None,
        created_by=ctx.user.id,
        visibility=body.visibility,
    )
