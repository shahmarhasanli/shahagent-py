"""PATCH /tools/api-connections/{id}: change a connection's name, base URL, default headers or
authentication. A credential left out is kept; `clear_credential` removes it."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator

from app.core.deps import DB
from app.features.api_tools.dependencies import (
    ToolsManagerCtx,
    check_auth,
    check_base_url,
    clean_headers,
    connection_tools,
    encrypt_credential,
    get_connection_or_404,
)
from app.features.api_tools.schemas import ApiConnectionOut

router = APIRouter()


class ApiConnectionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    base_url: str | None = Field(default=None, min_length=8, max_length=500)
    default_headers: dict[str, str] | None = None
    auth_type: Literal["none", "bearer", "api_key", "basic"] | None = None
    auth_header_name: str | None = Field(default=None, max_length=100)
    credential: str | None = Field(default=None, max_length=4000)  # write-only
    clear_credential: bool = False

    @field_validator("default_headers")
    @classmethod
    def _headers(cls, value):
        return None if value is None else clean_headers(value)


@router.patch("/{connection_id}", response_model=ApiConnectionOut)
async def update_connection(connection_id: str, body: ApiConnectionPatch, ctx: ToolsManagerCtx, db: DB):
    connection = await get_connection_or_404(db, connection_id)
    if body.base_url is not None and body.base_url.strip().rstrip("/") != connection.base_url:
        await check_base_url(body.base_url)
        connection.base_url = body.base_url.strip().rstrip("/")
        connection.last_error = None
    for field in ("name", "description", "default_headers", "auth_type"):
        value = getattr(body, field)
        if value is not None:
            setattr(connection, field, value.strip() if field == "name" else value)
    if "auth_header_name" in body.model_fields_set:
        connection.auth_header_name = (body.auth_header_name or "").strip() or None
    if body.clear_credential:
        connection.credential = None
    if body.credential:
        connection.credential = encrypt_credential(body.credential)
    check_auth(connection.auth_type, connection.auth_header_name, bool(connection.credential))
    await db.commit()
    await db.refresh(connection)
    return ApiConnectionOut.of(connection, await connection_tools(db, connection_id))
