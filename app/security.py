import base64
import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta

import jwt

from app.config import get_settings

_PBKDF2_ITERATIONS = 390_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt_b64, digest_b64 = stored.split("$")
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(iterations))
    return hmac.compare_digest(digest, base64.b64decode(digest_b64))


def _encode(claims: dict, expires: timedelta) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {**claims, "iat": now, "exp": now + expires}
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm)


def decode_token(token: str, expected_type: str) -> dict:
    s = get_settings()
    payload = jwt.decode(token, s.jwt_secret, algorithms=[s.jwt_algorithm])
    if payload.get("typ") != expected_type:
        raise jwt.InvalidTokenError("wrong token type")
    return payload


def create_access_token(user_id: str) -> str:
    return _encode({"sub": user_id, "typ": "access"}, timedelta(minutes=get_settings().access_token_minutes))


def create_widget_token(session_id: str, tenant_id: str, expires: timedelta) -> str:
    return _encode({"sub": session_id, "tid": tenant_id, "typ": "widget"}, expires)


def create_stream_ticket(session_id: str, tenant_id: str, expires: timedelta) -> str:
    """Short-lived, single-use ticket for opening the widget SSE stream (EventSource can't send
    headers, so this goes in the URL instead of the long-lived session token)."""
    claims = {"sub": session_id, "tid": tenant_id, "typ": "stream", "jti": secrets.token_urlsafe(12)}
    return _encode(claims, expires)


def create_mcp_oauth_state(server_id: str, tenant_id: str, nonce: str, expires: timedelta) -> str:
    """The `state` of an MCP OAuth sign-in: says which workspace and server the vendor's answer
    belongs to, and can't be forged or reused after `expires` (the nonce must match the server's
    pending sign-in)."""
    return _encode({"sub": server_id, "tid": tenant_id, "nonce": nonce, "typ": "mcp_oauth"}, expires)
