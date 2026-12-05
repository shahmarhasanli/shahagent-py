"""Maintenance loop for the AI module, inside the API process.

Started and stopped by the app lifespan (app.features.start_workers) when
AI_MAINTENANCE_WORKER_ENABLED is on, and runs every AI_MAINTENANCE_INTERVAL_SECONDS:

- Refund approvals not decided within AI_APPROVAL_TTL_HOURS expire: the conversation goes to a
  human and the inbox card closes. Each one is claimed atomically (agent.expire_approval), so
  several API processes can run this safely.
- Runs older than AI_RUN_DETAIL_DAYS lose their step and tool details; tokens, cost and timing
  stay, because the budget and usage history need them.

Tests don't start it; they call `worker.run_once()`.
"""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update

from app.config import get_settings
from app.db import SessionLocal
from app.features.ai import agent
from app.features.ai.models import AiRun

log = logging.getLogger(__name__)


async def expire_overdue_approvals() -> int:
    cutoff = datetime.now(UTC) - timedelta(hours=get_settings().ai_approval_ttl_hours)
    async with SessionLocal() as db:
        # Crosses workspaces on purpose: only to find which runs are overdue. Each one is then
        # expired in a session bound to its own workspace.
        overdue = (
            await db.execute(
                select(AiRun.tenant_id, AiRun.id)
                .where(AiRun.status == agent.APPROVAL_STATUS, AiRun.created_at < cutoff)
                .execution_options(skip_tenant_filter=True)
            )
        ).all()
    expired = 0
    for tenant_id, run_id in overdue:
        try:
            expired += await agent.expire_approval(tenant_id, run_id)
        except Exception:
            log.exception("Could not expire refund approval %s", run_id)
    return expired


async def trim_run_details() -> int:
    cutoff = datetime.now(UTC) - timedelta(days=get_settings().ai_run_detail_days)
    async with SessionLocal() as db:
        # Crosses workspaces on purpose: the same retention rule for every workspace, and it only
        # clears detail columns; nothing is read back.
        result = await db.execute(
            update(AiRun)
            .where(
                AiRun.created_at < cutoff,
                AiRun.status != agent.APPROVAL_STATUS,
                or_(func.json_array_length(AiRun.steps) > 0, func.json_array_length(AiRun.tool_calls) > 0),
            )
            .values(steps=[], tool_calls=[])
            # No session sync: nothing is loaded here, and its extra SELECT wouldn't carry the opt-out.
            .execution_options(skip_tenant_filter=True, synchronize_session=False)
        )
        await db.commit()
    return result.rowcount


class MaintenanceWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    async def run_once(self) -> dict[str, int]:
        return {"expired_approvals": await expire_overdue_approvals(), "trimmed_runs": await trim_run_details()}

    async def _loop(self) -> None:
        interval = get_settings().ai_maintenance_interval_seconds
        while True:
            try:
                done = await self.run_once()
                if any(done.values()):
                    log.info("AI maintenance: %s", done)
            except Exception:
                log.exception("AI maintenance iteration failed")
            await asyncio.sleep(interval)

    def start(self) -> None:
        if not get_settings().ai_maintenance_worker_enabled or self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(), name="ai-maintenance-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None


worker = MaintenanceWorker()
