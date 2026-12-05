"""In-process pub/sub for real-time updates (SSE).

Topics: `conv:<conversation_id>` for widget visitors and `tenant:<tenant_id>` for the staff inbox.
This works for a single process. For several workers, swap it for Redis pub/sub
(the .NET app uses Redis for the same purpose) behind the same publish/subscribe API.
"""

import asyncio
import json
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class EventBroker:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue]] = defaultdict(set)

    def publish(self, topic: str, event: str, data: dict) -> None:
        payload = {"event": event, "data": data}
        for q in list(self._subs.get(topic, ())):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass  # slow consumer; drop rather than block the publisher

    @asynccontextmanager
    async def subscribe(self, topic: str) -> AsyncIterator[asyncio.Queue]:
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._subs[topic].add(q)
        try:
            yield q
        finally:
            self._subs[topic].discard(q)
            if not self._subs[topic]:
                self._subs.pop(topic, None)


broker = EventBroker()


async def sse_stream(topic: str, keepalive_seconds: float = 15.0) -> AsyncIterator[str]:
    async with broker.subscribe(topic) as q:
        yield ": connected\n\n"
        while True:
            try:
                item = await asyncio.wait_for(q.get(), timeout=keepalive_seconds)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue
            yield f"event: {item['event']}\ndata: {json.dumps(item['data'], default=str)}\n\n"
