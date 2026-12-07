"""Reading an OpenAPI 3.x spec (JSON or YAML) into tool definitions, for the import slices.

- Each operation (GET, POST, PUT, PATCH, DELETE) becomes one candidate tool. Its parameters come
  from the path item and the operation (path, query, header), and from a JSON request body's
  top-level properties (body).
- Local `$ref`s (`#/components/...`) are resolved one level at a time where a value is read, so a
  recursive schema can't loop. External refs aren't fetched.
- Header parameters the connection sets itself (Authorization, Content-Type ...) are left out:
  the connection's authentication covers them. Optional cookie parameters are left out too.
- An operation that can't become a working tool is still listed, with `problem` saying why, so
  staff see what was skipped.
- Caps: SPEC_MAX_BYTES of text, MAX_OPERATIONS operations, and a budget on `$ref` lookups.
"""

import json
import re
from dataclasses import dataclass, field

import yaml

from app.features.api_tools import service
from app.features.api_tools.models import ParamLocation

SPEC_MAX_BYTES = 2_000_000
MAX_OPERATIONS = 500
MAX_PARAMETERS = 50
_REF_BUDGET = 50_000
_TYPES = ("string", "integer", "number", "boolean", "array", "object")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")  # getOrderById -> get_Order_By_Id
_NAME_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


class SpecError(ValueError):
    """The text isn't an OpenAPI 3.x spec this server can read. Safe to show to staff."""


@dataclass
class Operation:
    key: str  # "GET /orders/{id}": unique within the spec
    method: str
    path: str
    name_hint: str  # operationId, or the method and path; slugified into the tool name
    display_name: str
    description: str
    parameters: list[dict] = field(default_factory=list)
    problem: str | None = None  # why it can't be imported; None when it can


@dataclass
class Spec:
    title: str
    version: str
    servers: list[str]
    operations: list[Operation]


def parse(text: str) -> dict:
    """The spec as a dict. Raises SpecError for anything too big, unreadable or not OpenAPI 3."""
    if len(text.encode("utf-8", errors="replace")) > SPEC_MAX_BYTES:
        raise SpecError(f"The spec is larger than {SPEC_MAX_BYTES // 1_000_000} MB")
    text = text.strip()
    if not text:
        raise SpecError("The spec is empty")
    try:
        data = json.loads(text) if text.startswith("{") else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError):
        raise SpecError("The spec is not valid JSON or YAML") from None
    if not isinstance(data, dict):
        raise SpecError("The spec is not an OpenAPI document")
    if "swagger" in data:
        raise SpecError("Swagger 2.0 specs aren't supported: convert it to OpenAPI 3 first")
    if not str(data.get("openapi", "")).startswith("3."):
        raise SpecError("Only OpenAPI 3.x specs are supported")
    if not isinstance(data.get("paths"), dict) or not data["paths"]:
        raise SpecError("The spec has no paths")
    return data


class _Resolver:
    def __init__(self, spec: dict):
        self.spec, self.budget = spec, _REF_BUDGET

    def __call__(self, node: object) -> object:
        """Follow `$ref`s until a value that isn't one; {} when it points nowhere."""
        seen: set[str] = set()
        while isinstance(node, dict) and "$ref" in node:
            ref = node["$ref"]
            self.budget -= 1
            if self.budget < 0:
                raise SpecError("The spec has too many references")
            if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen:
                return {}  # external or circular: treated as an unknown schema
            seen.add(ref)
            node = self.spec
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                node = node.get(part) if isinstance(node, dict) else None
        return node if node is not None else {}


def _type(schema: dict, resolve: _Resolver) -> str:
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    if kind in _TYPES:
        return kind
    for combo in ("allOf", "oneOf", "anyOf"):
        parts = [resolve(s) for s in schema.get(combo) or []]
        kinds = {_type(p, resolve) for p in parts if isinstance(p, dict) and p.get("type") != "null"}
        if len(kinds) == 1:
            return kinds.pop()
    if "properties" in schema:
        return "object"
    if "items" in schema:
        return "array"
    return "string"


def _properties(schema: dict, resolve: _Resolver) -> tuple[dict, set[str]]:
    """Top-level properties and required names of an object schema, merging allOf parts."""
    props, required = dict(schema.get("properties") or {}), set(schema.get("required") or [])
    for part in schema.get("allOf") or []:
        part = resolve(part)
        if isinstance(part, dict):
            props.update(part.get("properties") or {})
            required |= set(part.get("required") or [])
    return props, required


def _param(name: str, location: str, schema: object, description: str, required: bool, resolve) -> dict:
    schema = resolve(schema) if schema else {}
    schema = schema if isinstance(schema, dict) else {}
    kind = _type(schema, resolve)
    out = {
        "name": name,
        "location": location,
        "type": kind,
        "description": (description or schema.get("description") or "").strip()[:1000],
        "required": required or location == ParamLocation.PATH,
    }
    enum = schema.get("enum")
    if kind == "string" and isinstance(enum, list) and 0 < len(enum) <= 100 and all(isinstance(e, str) for e in enum):
        out["enum"] = enum
    return out


def _json_body(request_body: dict) -> dict | None:
    content = request_body.get("content") or {}
    for media, value in content.items():
        if media.split(";")[0].strip() == "application/json" or media.endswith("+json"):
            return value if isinstance(value, dict) else {}
    return None


def _operation(path: str, method: str, item: dict, op: dict, resolve: _Resolver) -> Operation:
    key = f"{method} {path}"
    summary = str(op.get("summary") or "").strip()
    details = str(op.get("description") or "").strip()
    operation_id = str(op.get("operationId") or "").strip()
    result = Operation(
        key=key,
        method=method,
        path=path,
        name_hint=_CAMEL.sub("_", operation_id) or f"{method.lower()} {path}",
        display_name=(summary or operation_id or key)[:200],
        description="\n\n".join(p for p in (summary, details) if p)[:4000],
    )
    problems: list[str] = []

    declared: dict[tuple[str, str], dict] = {}
    for raw in [*(item.get("parameters") or []), *(op.get("parameters") or [])]:
        p = resolve(raw)
        if isinstance(p, dict) and p.get("name") and p.get("in"):
            declared[(str(p["name"]), str(p["in"]))] = p  # the operation's own win over the path's
    for (name, location), p in declared.items():
        required = bool(p.get("required"))
        if location == "cookie":
            if required:
                problems.append(f"it needs the cookie {name}")
            continue
        if location == ParamLocation.HEADER and name.lower() in service.RESERVED_HEADERS:
            continue  # set by the connection
        if location not in (ParamLocation.PATH, ParamLocation.QUERY, ParamLocation.HEADER):
            continue
        if not (1 <= len(name) <= 64 and set(name) <= _NAME_OK):
            problems.append(f"the parameter name {name!r} can't be used")
            continue
        result.parameters.append(_param(name, location, p.get("schema"), p.get("description", ""), required, resolve))

    body = resolve(op.get("requestBody")) if op.get("requestBody") else None
    if isinstance(body, dict) and method != "GET":
        media = _json_body(body)
        schema = resolve(media.get("schema")) if media and media.get("schema") else {}
        schema = schema if isinstance(schema, dict) else {}
        props, required = _properties(schema, resolve)
        if props:
            for name, prop in props.items():
                if not (1 <= len(name) <= 64 and set(name) <= _NAME_OK):
                    problems.append(f"the body field name {name!r} can't be used")
                    continue
                prop_schema = resolve(prop)
                description = prop_schema.get("description", "") if isinstance(prop_schema, dict) else ""
                result.parameters.append(_param(name, ParamLocation.BODY, prop, description, name in required, resolve))
        elif body.get("required"):
            problems.append(
                "its request body isn't JSON" if media is None else "its request body isn't a JSON object with fields"
            )

    if len(result.parameters) > MAX_PARAMETERS:
        problems.append(f"it has more than {MAX_PARAMETERS} parameters")
    if not problems:
        try:
            service.check_definition(method, path, result.parameters)
        except service.DefinitionError as e:
            problems.append(str(e))
    if len(path) > 500:
        problems.append("its path is longer than 500 characters")
    result.problem = "; ".join(problems)[:500] or None
    return result


def read(text: str) -> Spec:
    """Parse the text and list its operations. Raises SpecError."""
    spec = parse(text)
    resolve = _Resolver(spec)
    info = spec.get("info") if isinstance(spec.get("info"), dict) else {}
    servers = [
        str(s["url"]) for s in spec.get("servers") or [] if isinstance(s, dict) and isinstance(s.get("url"), str)
    ]
    operations: list[Operation] = []
    for path, item in spec["paths"].items():
        item = resolve(item)
        if not isinstance(item, dict) or not isinstance(path, str):
            continue
        for method in service.METHODS:
            op = item.get(method.lower())
            if not isinstance(op, dict):
                continue
            if len(operations) >= MAX_OPERATIONS:
                raise SpecError(f"The spec has more than {MAX_OPERATIONS} operations")
            operations.append(_operation(path, method, item, op, resolve))
    if not operations:
        raise SpecError("The spec has no GET, POST, PUT, PATCH or DELETE operations")
    return Spec(str(info.get("title") or ""), str(info.get("version") or ""), servers, operations)
