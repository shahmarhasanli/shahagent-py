"""POST /knowledge/documents/upload: add a PDF, TXT or MD file to the knowledge base (admins)."""

import json

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool

from app.core.deps import DB, AdminCtx
from app.features.knowledge import service as knowledge
from app.features.knowledge.schemas import KnowledgeDocumentOut

router = APIRouter()

MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@router.post("/documents/upload", response_model=KnowledgeDocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    ctx: AdminCtx,
    db: DB,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    tags: str = Form("[]", description='JSON array, e.g. ["pricing"]'),
):
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "File too large (max 20 MB)")
    try:
        tag_list = json.loads(tags)
        if not isinstance(tag_list, list):
            raise ValueError
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "tags must be a JSON array") from None
    filename = file.filename or "upload"
    mime = file.content_type or "application/octet-stream"
    try:
        # PDF parsing is CPU-bound; run it off the event loop so other requests keep flowing.
        text = await run_in_threadpool(knowledge.extract_text, filename, mime, data)
    except ValueError as e:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(e)) from e
    if not text.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "No text could be extracted from the file")
    return await knowledge.ingest_document(
        db,
        title=title or filename,
        content=text,
        tags=[str(t) for t in tag_list],
        source_filename=filename,
        mime_type=mime,
        created_by=ctx.user.id,
    )
