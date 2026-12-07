"""Credentials workspaces store (MCP server tokens, API keys), encrypted at rest.

Fernet (AES with an HMAC) with `SECRETS_ENCRYPTION_KEY`. Store only `encrypt(value)` in the
database and decrypt right before a call. APIs never return a stored credential: they say whether
one is set (`has_credential`). Never log the plain value.
"""

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


class SecretsUnavailable(Exception):
    """No usable SECRETS_ENCRYPTION_KEY, or a value encrypted with another key."""


@lru_cache
def _fernet(key: str | None) -> Fernet:
    if not key:
        raise SecretsUnavailable("Set SECRETS_ENCRYPTION_KEY to store credentials")
    try:
        return Fernet(key.encode())
    except ValueError as e:
        raise SecretsUnavailable("SECRETS_ENCRYPTION_KEY is not a valid Fernet key") from e


def available() -> bool:
    try:
        _fernet(get_settings().secrets_encryption_key)
    except SecretsUnavailable:
        return False
    return True


def encrypt(value: str) -> str:
    return _fernet(get_settings().secrets_encryption_key).encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet(get_settings().secrets_encryption_key).decrypt(token.encode()).decode()
    except InvalidToken as e:
        raise SecretsUnavailable("A stored credential can't be read with the current key; save it again") from e
