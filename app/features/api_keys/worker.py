"""Background loop that sends API key webhooks inside the API process.

Started and stopped by the app lifespan (app.features.start_workers). It wakes up when a delivery
is queued, and otherwise polls every WEBHOOK_WORKER_POLL_SECONDS (retries come due by time). Every
hour it deletes deliveries past WEBHOOK_DELIVERY_DAYS. Tests don't start it; they call `drain()`.
"""

import asyncio
import contextlib
import logging
import time

from app.config import get_settings
from app.features.api_keys import service, webhooks

log = logging.getLogger(__name__)

_CLEANUP_EVERY = 3600.0  # seconds


class WebhookWorker:
    def __init__(self) -> None:
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def notify(self) -> None:
        self._wake.set()

    async def run_once(self) -> bool:
        """Send one due delivery if there is one. Returns whether there was one."""
        claimed = await webhooks.claim_next()
        if claimed is None:
            return False
        await webhooks.deliver(*claimed)
        return True

    async def drain(self, max_deliveries: int = 100) -> int:
        """Send due deliveries until none is left (or max_deliveries). Returns how many were sent."""
        count = 0
        while count < max_deliveries and await self.run_once():
            count += 1
        return count

    async def _loop(self) -> None:
        poll = get_settings().webhook_worker_poll_seconds
        last_cleanup = 0.0
        while True:
            self._wake.clear()
            if time.monotonic() - last_cleanup > _CLEANUP_EVERY:
                last_cleanup = time.monotonic()
                try:
                    await webhooks.delete_old()
                except Exception:
                    log.exception("Webhook cleanup failed")
            try:
                worked = await self.run_once()
            except Exception:
                log.exception("Webhook worker iteration failed")
                worked = False
            if not worked:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=poll)

    def start(self) -> None:
        if not get_settings().webhook_worker_enabled or self._task is not None:
            return
        service.delivery_listeners.append(self.notify)
        self._task = asyncio.create_task(self._loop(), name="webhook-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        service.delivery_listeners.remove(self.notify)


worker = WebhookWorker()
