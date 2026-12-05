"""Background loop that runs knowledge ingestion jobs inside the API process.

Started and stopped by the app lifespan (app.features.start_workers). It wakes up when a job is
queued, and otherwise polls every KNOWLEDGE_WORKER_POLL_SECONDS (for retries that come due).
Tests don't start it; they call `worker.drain()` to run queued jobs deterministically.
"""

import asyncio
import contextlib
import logging

from app.config import get_settings
from app.features.knowledge import ingestion

log = logging.getLogger(__name__)


class IngestionWorker:
    def __init__(self) -> None:
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def notify(self) -> None:
        self._wake.set()

    async def run_once(self) -> bool:
        """Run one job if one is due. Returns whether there was one."""
        job = await ingestion.claim_next_job()
        if job is None:
            return False
        await ingestion.process_job(job)
        return True

    async def drain(self, max_jobs: int = 100) -> int:
        """Run jobs until none is due (or max_jobs). Returns how many ran."""
        count = 0
        while count < max_jobs and await self.run_once():
            count += 1
        return count

    async def _loop(self) -> None:
        poll = get_settings().knowledge_worker_poll_seconds
        try:  # documents built with an older index, embedding model or context setting
            await ingestion.queue_outdated_documents()
        except Exception:
            log.exception("Could not queue outdated knowledge documents")
        while True:
            self._wake.clear()
            try:
                worked = await self.run_once()
            except Exception:
                log.exception("Knowledge ingestion worker iteration failed")
                worked = False
            if not worked:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=poll)

    def start(self) -> None:
        if not get_settings().knowledge_worker_enabled or self._task is not None:
            return
        ingestion.enqueue_listeners.append(self.notify)
        self._task = asyncio.create_task(self._loop(), name="knowledge-ingestion-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        ingestion.enqueue_listeners.remove(self.notify)


worker = IngestionWorker()
