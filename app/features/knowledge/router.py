"""Knowledge module: composes its use-case slices into one router.

Chunking, extraction and search live in service.py because the AI tools use them too; the
document lifecycle (storage, background indexing, reprocess, delete) lives in ingestion.py.
"""

from fastapi import APIRouter

from app.features.knowledge.use_cases import (
    add_text_document,
    delete_document,
    list_documents,
    reprocess_document,
    search,
    upload_document,
)

PREFIX = "/knowledge"
router = APIRouter(tags=["knowledge"])
for use_case in (list_documents, add_text_document, upload_document, reprocess_document, delete_document, search):
    router.include_router(use_case.router, prefix=PREFIX)
