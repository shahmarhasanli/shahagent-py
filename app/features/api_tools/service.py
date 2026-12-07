"""API tools: turning a tool definition into an input schema and an HTTP request, and handing the
workspace's published tools to the agent.

- `input_schema(parameters)` builds the schema the AI fills in. When every parameter has a simple
  type, it is strict (optional parameters become nullable and every property is required);
  otherwise it is sent non-strict and checked before each call.
- `build_request` puts each argument where its parameter says: path segments (URL-encoded, so a
  value can't add path segments), query string, headers or the JSON body. Connection headers come
  first, tool headers override them, and authentication is applied last so nothing overrides it.
- Calls go through `outbound.fetch` (https, public addresses, timeout, size cap). No DB session is
  open meanwhile: callers snapshot what they need (`ConnectionRef`) first.
- Results are untrusted text from another system: cut to `max_result_chars`, never logged.

The agent's tool types come from `app.features.ai.tools` (ai/service.py can't re-export them
without an import cycle).
"""

import base64
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import outbound, secrets
from app.features.ai import tools as ai_tools
from app.features.ai.tools import (
    CUSTOMER,
    STAFF,
    Tool,
    ToolContext,
    ToolError,
    register_tool_names,
    register_tool_provider,
)
from app.features.api_tools.models import ApiAuthType, ApiConnection, ApiTool, ParamLocation

USE_CASES = (CUSTOMER, STAFF)
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
SIMPLE_TYPES = ("string", "integer", "number", "boolean")
_PATH_VAR = re.compile(r"\{([^{}]+)\}")
# Headers a tool parameter may not set: the connection's auth and what the HTTP client manages.
RESERVED_HEADERS = {"authorization", "host", "content-length", "content-type", "cookie", "transfer-encoding"}


class ApiCallError(Exception):
    """A call didn't get an answer (blocked, unreachable, timed out). Safe to show to staff."""

    def __init__(self, message: str, *, transient: bool = False, blocked: bool = False):
        super().__init__(message)
        self.transient = transient
        self.blocked = blocked


class DefinitionError(ValueError):
    """A tool definition that can't work (path variables, parameter names, body on GET)."""


# ---------- definitions ----------


def slugify(value: str, limit: int = 20) -> str:
    return ai_tools.slugify(value, limit, fallback="api")


def tool_name(connection_slug: str, name: str, taken: set[str]) -> str:
    return ai_tools.unique_tool_name(connection_slug, name, taken)


def check_definition(method: str, path: str, parameters: list[dict]) -> None:
    """Raise DefinitionError when the path, parameters and method don't fit together."""
    if not path.startswith("/"):
        raise DefinitionError("The path must start with /")
    names = [p["name"] for p in parameters]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise DefinitionError(f"Parameter names must be unique: {', '.join(duplicates)}")
    in_path = set(_PATH_VAR.findall(path))
    path_params = {p["name"] for p in parameters if p["location"] == ParamLocation.PATH}
    if in_path != path_params:
        missing, extra = sorted(in_path - path_params), sorted(path_params - in_path)
        parts = [f"no path parameter for {{{m}}}" for m in missing] + [f"{e} is not in the path" for e in extra]
        raise DefinitionError("Path and parameters don't match: " + "; ".join(parts))
    if any(p["location"] == ParamLocation.PATH and not p.get("required", True) for p in parameters):
        raise DefinitionError("Path parameters are always required")
    if method == "GET" and any(p["location"] == ParamLocation.BODY for p in parameters):
        raise DefinitionError("A GET request has no body: use query parameters")
    bad = [
        p["name"] for p in parameters if p["location"] == ParamLocation.HEADER and p["name"].lower() in RESERVED_HEADERS
    ]
    if bad:
        raise DefinitionError(f"These headers can't be tool parameters: {', '.join(bad)}")


def _param_schema(p: dict, *, nullable: bool) -> dict:
    kind = p.get("type", "string")
    schema: dict = {"type": [kind, "null"] if nullable else kind}
    if kind == "array":
        schema["items"] = {"type": "string"}
    if kind == "object":
        schema["additionalProperties"] = True
    if p.get("enum") and kind == "string":
        schema["enum"] = [*p["enum"], *([None] if nullable else [])]
    if p.get("description"):
        schema["description"] = p["description"]
    return schema


def input_schema(parameters: list[dict]) -> tuple[dict, bool]:
    """The tool's input schema and whether it can be strict."""
    strict = all(p.get("type", "string") in (*SIMPLE_TYPES, "array") for p in parameters)
    properties = {
        p["name"]: _param_schema(p, nullable=strict and not p.get("required", False) and p["location"] != "path")
        for p in parameters
    }
    required = list(properties) if strict else [p["name"] for p in parameters if p.get("required")]
    schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
    return schema, strict


def new_tool(
    connection: ApiConnection,
    name: str,
    *,
    display_name: str,
    description: str,
    method: str,
    path: str,
    parameters: list[dict],
    published: bool = False,
    use_cases: list[str] | None = None,
    timeout_s: int = 20,
    max_result_chars: int = 8000,
) -> ApiTool:
    """A new tool on the connection from checked parameters (check_definition first). A GET is
    read-only; without use cases it is enabled for suggested replies only."""
    schema, strict = input_schema(parameters)
    return ApiTool(
        connection_id=connection.id,
        name=name,
        display_name=display_name.strip(),
        description=description,
        method=method,
        path=path.strip(),
        parameters=parameters,
        input_schema=schema,
        strict=strict,
        read_only=method == "GET",
        published=published,
        use_cases=sorted(set(use_cases)) if use_cases is not None else [STAFF],
        timeout_s=timeout_s,
        max_result_chars=max_result_chars,
    )


# ---------- requests ----------


@dataclass(frozen=True)
class ConnectionRef:
    """What a call needs, copied out of the DB so no session stays open during it."""

    base_url: str
    default_headers: dict
    auth_type: str
    auth_header_name: str | None
    credential: str | None  # still encrypted

    @classmethod
    def of(cls, connection: ApiConnection) -> "ConnectionRef":
        return cls(
            connection.base_url,
            dict(connection.default_headers or {}),
            connection.auth_type,
            connection.auth_header_name,
            connection.credential,
        )

    def auth_headers(self) -> dict[str, str]:
        if self.auth_type == ApiAuthType.NONE or not self.credential:
            return {}
        try:
            value = secrets.decrypt(self.credential)
        except secrets.SecretsUnavailable as e:
            raise ApiCallError(str(e)) from None
        if self.auth_type == ApiAuthType.BEARER:
            return {"Authorization": f"Bearer {value}"}
        if self.auth_type == ApiAuthType.BASIC:
            return {"Authorization": "Basic " + base64.b64encode(value.encode()).decode()}
        return {self.auth_header_name or "X-API-Key": value}


@dataclass(frozen=True)
class ToolSpec:
    method: str
    path: str
    parameters: tuple[dict, ...]
    timeout_s: int
    max_result_chars: int

    @classmethod
    def of(cls, tool: ApiTool) -> "ToolSpec":
        return cls(tool.method, tool.path, tuple(tool.parameters or []), tool.timeout_s, tool.max_result_chars)


@dataclass
class Request:
    method: str
    url: str
    headers: dict[str, str]
    params: dict
    json: dict | None


def _segment(value: object) -> str:
    text = str(value).lower() if isinstance(value, bool) else str(value)
    if text in ("", ".", ".."):
        raise ToolError(ToolError.VALIDATION, f"{text!r} can't be used in the URL path")
    return quote(text, safe="")


def build_request(conn: ConnectionRef, spec: ToolSpec, args: dict) -> Request:
    """Place each argument where its parameter says. Missing or null optional values are left out."""
    path_values, params, headers, body = {}, {}, dict(conn.default_headers), {}
    for p in spec.parameters:
        value = args.get(p["name"])
        if value is None:
            if p.get("required"):
                raise ToolError(ToolError.VALIDATION, f"{p['name']} is required")
            continue
        location = p["location"]
        if location == ParamLocation.PATH:
            path_values[p["name"]] = _segment(value)
        elif location == ParamLocation.QUERY:
            params[p["name"]] = str(value).lower() if isinstance(value, bool) else value
        elif location == ParamLocation.HEADER:
            headers[p["name"]] = str(value)
        else:
            body[p["name"]] = value
    path = _PATH_VAR.sub(lambda m: path_values[m.group(1)], spec.path)
    headers.update(conn.auth_headers())
    has_body = spec.method != "GET" and any(p["location"] == ParamLocation.BODY for p in spec.parameters)
    return Request(spec.method, conn.base_url.rstrip("/") + path, headers, params, body if has_body else None)


@dataclass
class CallResult:
    status: int
    text: str  # the body, cut to max_result_chars
    duration_ms: int


async def send(conn: ConnectionRef, spec: ToolSpec, args: dict) -> CallResult:
    """Build and send the request. Raises ToolError for bad arguments and ApiCallError when there is
    no answer; any HTTP status is returned."""
    req = build_request(conn, spec, args)
    started = time.perf_counter()
    try:
        resp = await outbound.fetch(
            req.method,
            req.url,
            headers=req.headers,
            params=req.params or None,
            json=req.json,
            timeout_s=spec.timeout_s,
            max_bytes=spec.max_result_chars * 4 + 1024,
        )
    except outbound.BlockedDestination as e:
        raise ApiCallError(str(e), blocked=True) from None
    except outbound.OutboundError as e:
        raise ApiCallError(str(e), transient=True) from None
    text = resp.text
    if len(text) > spec.max_result_chars or resp.truncated:
        text = text[: spec.max_result_chars] + f"\n[cut at {spec.max_result_chars} characters]"
    return CallResult(resp.status, text, round((time.perf_counter() - started) * 1000))


async def check_connection(conn: ConnectionRef, path: str = "") -> CallResult:
    """One GET to the base URL (or base URL + path) with the connection's headers and auth."""
    spec = ToolSpec("GET", "/" + path.lstrip("/") if path else "", (), 15, 2000)
    return await send(conn, spec, {})


def status_error(status: int, text: str) -> ToolError | None:
    """The ToolError an HTTP status means for the model, or None for success."""
    if status < 400:
        return None
    detail = text[:500]
    if status in (401, 403):
        return ToolError(
            ToolError.PERMISSION,
            f"The API refused the request (HTTP {status}). The connection's credentials may be wrong or expired; "
            "a team member needs to check them.",
        )
    if status == 429 or status >= 500:
        return ToolError(ToolError.TRANSIENT, f"The API answered HTTP {status}: {detail}", retryable=True)
    return ToolError(ToolError.BUSINESS, f"The API answered HTTP {status}: {detail}")


# ---------- tools for the agent ----------


def _handler(conn: ConnectionRef, spec: ToolSpec):
    async def run(ctx: ToolContext, args: dict) -> str:
        try:
            result = await send(conn, spec, args)
        except ApiCallError as e:
            if e.blocked:
                raise ToolError(ToolError.PERMISSION, "This tool's API address is not allowed.") from None
            category = ToolError.TRANSIENT if e.transient else ToolError.BUSINESS
            raise ToolError(category, str(e), retryable=e.transient) from None
        error = status_error(result.status, result.text)
        if error is not None:
            raise error
        return result.text or json.dumps({"status": result.status, "body": None})

    return run


def as_agent_tool(tool: ApiTool, connection: ApiConnection) -> Tool:
    return Tool(
        name=tool.name,
        description=tool.description or tool.display_name,
        input_schema=tool.input_schema,
        handler=_handler(ConnectionRef.of(connection), ToolSpec.of(tool)),
        audiences=frozenset(u for u in tool.use_cases if u in USE_CASES),
        strict=tool.strict,
        source="api",
        read_only=tool.read_only,
    )


async def provide(db: AsyncSession) -> list[Tool]:
    """The workspace's published API tools (the session is bound to the workspace)."""
    rows = await db.execute(
        select(ApiTool, ApiConnection)
        .join(ApiConnection, ApiConnection.id == ApiTool.connection_id)
        .where(ApiTool.published.is_(True))
    )
    return [as_agent_tool(tool, connection) for tool, connection in rows.all()]


async def names(db: AsyncSession) -> set[str]:
    return set((await db.scalars(select(ApiTool.name))).all())


register_tool_provider(provide)
register_tool_names(names)
