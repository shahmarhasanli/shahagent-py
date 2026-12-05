"""GET /knowledge/evals: the workspace's evaluation questions, each with the document that should
answer it (or none, when the knowledge base should have no answer) and the facts a good answer has."""

from dataclasses import asdict

from fastapi import APIRouter

from app.core.deps import DB
from app.features.knowledge import evals
from app.features.knowledge.dependencies import KnowledgeReaderCtx, reader_of
from app.features.knowledge.schemas import EvalCaseOut

router = APIRouter()


@router.get("/evals", response_model=list[EvalCaseOut])
async def list_eval_cases(ctx: KnowledgeReaderCtx, db: DB):
    return [EvalCaseOut(**asdict(case)) for case in await evals.load_cases(db, reader_of(ctx))]
