"""Background loop that runs queued workflow runs inside the API process.

Started and stopped by the app lifespan (app.features.start_workers). It wakes up when a run is
queued, and otherwise polls every WORKFLOW_WORKER_POLL_SECONDS. Every minute it also marks
abandoned runs failed and deletes runs past WORKFLOW_RUN_DAYS. Tests don't start it; they call
`worker.drain()` to run queued runs deterministically.
"""

import asyncio
import contextlib
import logging
import time

from app.config import get_settings
from app.features.workflows import service

log = logging.getLogger(__name__)

_MAINTENANCE_EVERY = 60.0  # seconds


class WorkflowWorker:
    def __init__(self) -> None:
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def notify(self) -> None:
        self._wake.set()

    async def run_once(self) -> bool:
        """Run one queued run if there is one. Returns whether there was one."""
        claimed = await service.claim_next_run()
        if claimed is None:
            return False
        await service.execute(*claimed)
        return True

    async def drain(self, max_runs: int = 100) -> int:
        """Run queued runs until none is left (or max_runs). Returns how many ran."""
        count = 0
        while count < max_runs and await self.run_once():
            count += 1
        return count

    async def maintain(self) -> None:
        await service.fail_abandoned()
        await service.delete_old_runs()

    async def _loop(self) -> None:
        poll = get_settings().workflow_worker_poll_seconds
        last_maintenance = 0.0
        while True:
            self._wake.clear()
            if time.monotonic() - last_maintenance > _MAINTENANCE_EVERY:
                last_maintenance = time.monotonic()
                try:
                    await self.maintain()
                except Exception:
                    log.exception("Workflow maintenance failed")
            try:
                worked = await self.run_once()
            except Exception:
                log.exception("Workflow worker iteration failed")
                worked = False
            if not worked:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=poll)

    def start(self) -> None:
        if not get_settings().workflow_worker_enabled or self._task is not None:
            return
        service.run_listeners.append(self.notify)
        self._task = asyncio.create_task(self._loop(), name="workflow-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        service.run_listeners.remove(self.notify)


worker = WorkflowWorker()
