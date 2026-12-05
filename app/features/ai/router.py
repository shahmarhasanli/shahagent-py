"""AI module: composes its use-case slices into one router.

The agent loop (agent.py), tools (tools.py) and budgets (service.py) are shared by these slices
and by other modules that trigger replies, so they stay at module level.
"""

from fastapi import APIRouter

from app.features.ai.use_cases import draft_reply, get_settings, get_usage, list_runs, reply_now, update_settings

PREFIX = "/ai"
router = APIRouter(tags=["ai"])
for use_case in (get_settings, update_settings, get_usage, list_runs, reply_now, draft_reply):
    router.include_router(use_case.router, prefix=PREFIX)
