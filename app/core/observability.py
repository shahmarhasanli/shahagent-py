"""Request, workspace and run IDs on every log line.

Three context variables carry the IDs of what is being worked on: `request_id` (set by
`RequestIdMiddleware`, echoed in the `X-Request-Id` response header), `tenant_id` (set wherever a
session is bound to a workspace: the request dependencies and `tenant_session`) and `run_id` (an
AI run). asyncio copies context variables into new tasks, so background work started by a request
keeps its IDs.

A log-record factory adds the three IDs to every record, so they reach every handler (including
pytest's). `LOG_FORMAT=json` writes one JSON object per line; `text` (the default) keeps plain
lines with the IDs in brackets.

Log calls give IDs and error types, never message bodies, prompts or secrets.
"""

import json
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from app.config import get_settings

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
tenant_id: ContextVar[str | None] = ContextVar("tenant_id", default=None)
run_id: ContextVar[str | None] = ContextVar("run_id", default=None)

FIELDS = {"request_id": request_id, "tenant_id": tenant_id, "run_id": run_id}
REQUEST_ID_HEADER = "x-request-id"


@contextmanager
def bound(**values: str | None) -> Iterator[None]:
    """Set some of the IDs for the duration of a block."""
    tokens = [(FIELDS[name], FIELDS[name].set(value)) for name, value in values.items()]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def _install_record_factory() -> None:
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_adds_ids", False):
        return

    def factory(*args, **kwargs) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        for name, var in FIELDS.items():
            setattr(record, name, var.get())
        return record

    factory._adds_ids = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in FIELDS:
            if value := getattr(record, name, None):
                data[name] = value
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ids = " ".join(f"{n.removesuffix('_id')}={v}" for n in FIELDS if (v := getattr(record, n, None)))
        line = super().format(record)
        return f"{line} [{ids}]" if ids else line


def configure_logging() -> None:
    s = get_settings()
    _install_record_factory()
    handler = logging.StreamHandler()
    if s.log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(TextFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(s.log_level.upper())


_install_record_factory()  # IDs on records even before (or without) configure_logging, e.g. in tests


class RequestIdMiddleware:
    """Takes the caller's X-Request-Id (or makes one), binds it for the request and sends it back."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        given = dict(scope["headers"]).get(REQUEST_ID_HEADER.encode(), b"").decode("latin-1").strip()
        rid = given[:64] if given and given.isprintable() else uuid.uuid4().hex

        async def send_with_id(message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = [*message["headers"], (REQUEST_ID_HEADER.encode(), rid.encode())]
            await send(message)

        with bound(request_id=rid, tenant_id=None, run_id=None):
            await self.app(scope, receive, send_with_id)
