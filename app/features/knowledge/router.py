"""Knowledge module: composes its use-case slices into one router.

Search lives in service.py because the AI tools use it too; the document lifecycle (storage,
background indexing, reprocess, edit, delete) lives in ingestion.py, with parsing.py, chunking.py,
terms.py and ocr.py doing the indexing work.
"""

from fastapi import APIRouter

from app.features.knowledge.use_cases import (
    add_text_document,
    create_eval_case,
    delete_document,
    delete_eval_case,
    get_document_access,
    get_knowledge_settings,
    list_access_subjects,
    list_documents,
    list_eval_cases,
    list_retrieval_logs,
    reprocess_document,
    run_evals,
    search,
    set_document_access,
    tune_evals,
    update_document,
    update_eval_case,
    update_knowledge_settings,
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
    get_document_access,
    set_document_access,
    list_access_subjects,
    search,
    list_retrieval_logs,
    get_knowledge_settings,
    update_knowledge_settings,
    list_eval_cases,
    create_eval_case,
    run_evals,  # static /evals/... paths before /evals/{id}
    tune_evals,
    update_eval_case,
    delete_eval_case,
):
    router.include_router(use_case.router, prefix=PREFIX)
