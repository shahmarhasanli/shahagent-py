"""Shared by the API tool slices: permission guards, loaders and input checks."""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import outbound, secrets
from app.core.deps import requires
from app.features.ai.models import AiToolRule
from app.features.api_tools import openapi, service
from app.features.api_tools.models import ApiAuthType, ApiConnection, ApiTool
from app.features.api_tools.schemas import ParameterIn, SpecSource
from app.features.roles import service as roles
from app.features.roles.models import ResourceType

ToolsReaderCtx = requires("tools.read")
ToolsManagerCtx = requires("tools.manage")


async def get_connection_or_404(db: AsyncSession, connection_id: str) -> ApiConnection:
    connection = await db.get(ApiConnection, connection_id)
    if connection is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API connection not found")
    return connection


async def get_tool_or_404(db: AsyncSession, tool_id: str) -> ApiTool:
    tool = await db.get(ApiTool, tool_id)
    if tool is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API tool not found")
    return tool


async def connection_tools(db: AsyncSession, connection_id: str) -> list[ApiTool]:
    return list(
        (await db.scalars(select(ApiTool).where(ApiTool.connection_id == connection_id).order_by(ApiTool.name))).all()
    )


async def check_base_url(url: str) -> None:
    """422 unless the URL is one this server may call (https, public address)."""
    try:
        await outbound.check_url(url)
    except (outbound.BlockedDestination, outbound.OutboundError) as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None


def check_auth(auth_type: str, header_name: str | None, has_credential: bool) -> None:
    if auth_type == ApiAuthType.API_KEY and not (header_name or "").strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "API key auth needs a header name")
    if auth_type != ApiAuthType.NONE and not has_credential:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "This authentication needs a credential")


_NOT_DEFAULT_HEADERS = {"authorization", "host", "content-length", "cookie", "transfer-encoding"}


def clean_headers(headers: dict[str, str]) -> dict[str, str]:
    """Default headers of a connection: at most 30, no auth or transport headers (ValueError)."""
    if len(headers) > 30:
        raise ValueError("At most 30 default headers")
    out = {}
    for name, value in headers.items():
        name = name.strip()
        if not name or len(name) > 100 or len(value) > 2000:
            raise ValueError("Header names need 1-100 characters and values at most 2000")
        if name.lower() in _NOT_DEFAULT_HEADERS:
            raise ValueError(f"{name} can't be a default header (use the authentication settings)")
        out[name] = value
    return out


def encrypt_credential(value: str) -> str:
    if not secrets.available():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Credentials can't be saved: SECRETS_ENCRYPTION_KEY is not set"
        )
    return secrets.encrypt(value)


def definition(method: str, path: str, parameters: list[ParameterIn]) -> tuple[list[dict], dict, bool]:
    """Checked parameters, the input schema and whether it is strict; 422 when they don't fit."""
    params = [p.model_dump(exclude_none=True) for p in parameters]
    try:
        service.check_definition(method, path, params)
    except service.DefinitionError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
    schema, strict = service.input_schema(params)
    return params, schema, strict


async def forget_tools(db: AsyncSession, names: list[str]) -> None:
    """Drop the access rules and grants of deleted tools, so a later tool with the same name starts
    open."""
    for name in names:
        await roles.delete_grants(db, ResourceType.AI_TOOL, name)
        rule = await db.scalar(select(AiToolRule).where(AiToolRule.tool_name == name))
        if rule is not None:
            await db.delete(rule)


async def read_spec(source: SpecSource) -> openapi.Spec:
    """The spec's operations; 422 when it can't be read, 502 when its URL doesn't answer. Call it
    with no DB connection checked out: fetching a URL takes a while."""
    text = source.spec
    if text is None:
        try:
            resp = await outbound.fetch(
                "GET",
                source.url.strip(),
                headers={"Accept": "application/json, application/yaml, text/yaml"},
                max_bytes=openapi.SPEC_MAX_BYTES + 1,
                timeout_s=20,
            )
        except outbound.BlockedDestination as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
        except outbound.OutboundError as e:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Couldn't fetch the spec: {e}") from None
        if resp.status >= 400:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"The spec URL answered HTTP {resp.status}")
        if resp.truncated:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The spec is larger than 2 MB")
        text = resp.text
    try:
        return openapi.read(text)
    except openapi.SpecError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
