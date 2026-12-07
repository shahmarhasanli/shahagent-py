"""POST /tools/api-connections: connect a REST API (base URL, default headers, authentication)."""

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.core.deps import DB
from app.features.api_tools import service
from app.features.api_tools.dependencies import (
    ToolsManagerCtx,
    check_auth,
    check_base_url,
    clean_headers,
    encrypt_credential,
)
from app.features.api_tools.models import ApiAuthType, ApiConnection
from app.features.api_tools.schemas import ApiConnectionOut

router = APIRouter()


class ApiConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # Prefix of its tools' names ("crm" → crm_get_deal). Made from the name when left out.
    slug: str | None = Field(default=None, max_length=20, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    description: str = Field(default="", max_length=2000)
    base_url: str = Field(min_length=8, max_length=500)
    default_headers: dict[str, str] = Field(default_factory=dict)  # sent on every call; not secret
    auth_type: Literal["none", "bearer", "api_key", "basic"] = ApiAuthType.NONE
    auth_header_name: str | None = Field(default=None, max_length=100)
    credential: str | None = Field(default=None, max_length=4000)  # write-only

    @field_validator("default_headers")
    @classmethod
    def _headers(cls, value: dict[str, str]) -> dict[str, str]:
        return clean_headers(value)


@router.post("", response_model=ApiConnectionOut, status_code=status.HTTP_201_CREATED)
async def create_connection(body: ApiConnectionIn, ctx: ToolsManagerCtx, db: DB):
    await check_base_url(body.base_url)
    check_auth(body.auth_type, body.auth_header_name, bool(body.credential))
    taken = set((await db.scalars(select(ApiConnection.slug))).all())
    if body.slug is not None and body.slug in taken:
        raise HTTPException(status.HTTP_409_CONFLICT, "Another API connection already uses this slug")
    slug, n = body.slug or service.slugify(body.name), 2
    while slug in taken:
        slug = f"{service.slugify(body.name, 17)}_{n}"
        n += 1
    connection = ApiConnection(
        slug=slug,
        name=body.name.strip(),
        description=body.description,
        base_url=body.base_url.strip().rstrip("/"),
        default_headers=body.default_headers,
        auth_type=body.auth_type,
        auth_header_name=(body.auth_header_name or "").strip() or None,
        credential=encrypt_credential(body.credential) if body.credential else None,
    )
    db.add(connection)
    await db.commit()
    await db.refresh(connection)
    return ApiConnectionOut.of(connection, [])
