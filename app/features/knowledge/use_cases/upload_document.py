"""POST /knowledge/documents/upload: add a PDF, DOCX, XLSX, PPTX, HTML, TXT, MD, CSV or JSON file to the knowledge base (knowledge.manage).

The file is stored and indexed in the background: the response is 202 with status "uploaded".
Poll GET /knowledge/documents until it is "ready" (or "failed", with the reason in `error`).
Scanned PDF pages are read by Claude and count against the workspace's AI token budget.
"""

import json

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status

from app.core.deps import DB
from app.features.knowledge import ingestion
from app.features.knowledge.dependencies import KnowledgeManagerCtx
from app.features.knowledge.models import Visibility
from app.features.knowledge.schemas import KnowledgeDocumentOut

router = APIRouter()

MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@router.post("/documents/upload", response_model=KnowledgeDocumentOut, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    ctx: KnowledgeManagerCtx,
    db: DB,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    tags: str = Form("[]", description='JSON array, e.g. ["pricing"]'),
    visibility: str = Form(Visibility.INTERNAL, description="internal (default), customer_safe or public"),
):
    if visibility not in Visibility.ALL:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "visibility must be internal, customer_safe or public"
        )
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "File too large (max 20 MB)")
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The file is empty")
    try:
        tag_list = json.loads(tags)
        if not isinstance(tag_list, list):
            raise ValueError
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "tags must be a JSON array") from None
    filename = file.filename or "upload"
    try:
        return await ingestion.create_document(
            db,
            title=(title or filename)[:300],
            data=data,
            filename=filename,
            mime_type=file.content_type or "application/octet-stream",
            tags=[str(t) for t in tag_list],
            source_filename=filename[:300],
            created_by=ctx.user.id,
            visibility=visibility,
        )
    except ValueError as e:  # unsupported type: refused now rather than failing in the background
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(e)) from e
