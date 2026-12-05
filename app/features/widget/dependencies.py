"""Shared by the public widget slices: widget-key lookup, visitor sessions and stream tickets."""

import time
from datetime import UTC, datetime
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import DB, requires
from app.core.tenancy import SKIP_TENANT_FILTER, set_session_tenant
from app.features.widget.models import WebchatSession, WebWidget
from app.security import decode_token

WidgetManagerCtx = requires("widgets.manage")


def origin_allowed(widget: WebWidget, origin: str | None) -> bool:
    if not widget.allowed_origins:
        return True
    return origin is not None and origin.rstrip("/") in {o.rstrip("/") for o in widget.allowed_origins}


async def load_widget(db: AsyncSession, widget_key: str, origin: str | None) -> WebWidget:
    """Resolve a public widget key, then bind its workspace to the session."""
    # The one deliberate cross-workspace lookup: a public visitor only has the widget key, and
    # the key decides which workspace the request belongs to.
    widget = await db.scalar(
        select(WebWidget).where(WebWidget.widget_key == widget_key).execution_options(**{SKIP_TENANT_FILTER: True})
    )
    if widget is None or not widget.is_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Widget not found")
    if not origin_allowed(widget, origin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Origin not allowed for this widget")
    set_session_tenant(db, widget.tenant_id)
    return widget


async def load_session(db: AsyncSession, session_id: str, tenant_id: str) -> WebchatSession:
    set_session_tenant(db, tenant_id)
    session = await db.get(WebchatSession, session_id)
    if session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unknown widget session")
    expires = session.expires_at if session.expires_at.tzinfo else session.expires_at.replace(tzinfo=UTC)
    if expires < datetime.now(UTC):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Widget session expired")
    return session


_bearer = HTTPBearer(auto_error=False)


async def get_widget_session(
    db: DB, creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> WebchatSession:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing widget session token")
    try:
        payload = decode_token(creds.credentials, "widget")
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired widget session") from None
    return await load_session(db, payload["sub"], payload["tid"])


WidgetSession = Annotated[WebchatSession, Depends(get_widget_session)]


class _UsedTickets:
    """Remembers redeemed stream-ticket ids until they expire, so each ticket opens one stream.
    Per process; with several workers, use Redis SET NX with the ticket's TTL."""

    def __init__(self) -> None:
        self._used: dict[str, float] = {}

    def redeem(self, jti: str, exp: float) -> bool:
        now = time.time()
        if len(self._used) > 10_000:
            self._used = {k: v for k, v in self._used.items() if v > now}
        if jti in self._used:
            return False
        self._used[jti] = exp
        return True


used_tickets = _UsedTickets()


def redeem_stream_ticket(ticket: str) -> dict:
    try:
        payload = decode_token(ticket, "stream")
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired stream ticket") from None
    if not used_tickets.redeem(payload["jti"], payload["exp"]):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Stream ticket already used")
    return payload
