"""Knowledge module: composes its use-case slices into one router.

Search lives in service.py because the AI tools use it too; the document lifecycle (storage,
background indexing, reprocess, edit, delete) lives in ingestion.py, with parsing.py, chunking.py,
terms.py and ocr.py doing the indexing work.
"""

from fastapi import APIRouter

from app.features.knowledge.use_cases import (
    add_text_document,
    delete_document,
    list_documents,
    list_retrieval_logs,
    reprocess_document,
    search,
    update_document,
    upload_document,
)

PREFIX = "/knowledge"
router = APIRouter(tags=["knowledge"])
for use_case in (
    list_documents,
    add_text_document,
    upload_document,
    update_document,
    reprocess_document,
    delete_document,
    search,
    list_retrieval_logs,
):
    router.include_router(use_case.router, prefix=PREFIX)
