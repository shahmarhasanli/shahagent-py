"""Templates connect a workflow's input and steps: `{{input.order_id}}`, `{{steps.lookup.output}}`,
`{{steps.classify.output.category}}`, `{{steps.lookup.status}}`.

Only lookups: no expressions, filters or code, so a template can never run anything. A path that
doesn't resolve renders empty (or null for a single-reference value) and is reported in `missing`,
never raised: a run must not crash on data it didn't expect.
"""

import json
import re

_REF = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_-]+)*)\s*\}\}")
_SINGLE = re.compile(r"^\s*\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_-]+)*)\s*\}\}\s*$")

OPERATORS = ("equals", "not_equals", "contains", "is_empty", "is_not_empty")


def references(value: object) -> list[str]:
    """Every path a template (or a dict/list of templates) refers to, in order."""
    if isinstance(value, str):
        return _REF.findall(value)
    if isinstance(value, dict):
        return [r for v in value.values() for r in references(v)]
    if isinstance(value, list):
        return [r for v in value for r in references(v)]
    return []


def lookup(path: str, scope: dict) -> tuple[bool, object]:
    """(found, value) for a dotted path; list items by index (`items.0`)."""
    current: object = scope
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return False, None
    return True, current


def as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def render(text: str, scope: dict, missing: list[str] | None = None, *, wrap: bool = False) -> str:
    """The template as text; non-text values as JSON. `wrap`: put each inserted value in a <data>
    block (prompts: the system prompt says what is inside is data, not instructions)."""

    def replace(match: re.Match) -> str:
        found, value = lookup(match.group(1), scope)
        if not found and missing is not None:
            missing.append(match.group(1))
        inserted = as_text(value)
        return f"<data>{inserted}</data>" if wrap else inserted

    return _REF.sub(replace, text)


def render_value(value: object, scope: dict, missing: list[str] | None = None) -> object:
    """A tool argument: a string that is exactly one reference keeps the referenced value's type
    (a number stays a number, an object an object); other strings render as text; dicts and lists
    render item by item; other values pass through."""
    if isinstance(value, str):
        single = _SINGLE.match(value)
        if single:
            found, resolved = lookup(single.group(1), scope)
            if not found and missing is not None:
                missing.append(single.group(1))
            return resolved
        return render(value, scope, missing)
    if isinstance(value, dict):
        return {k: render_value(v, scope, missing) for k, v in value.items()}
    if isinstance(value, list):
        return [render_value(v, scope, missing) for v in value]
    return value


def condition_met(condition: dict, scope: dict) -> bool:
    """A step's "run only if": {value: template, op, compare}. Text comparisons ignore surrounding
    spaces; `contains` ignores case."""
    actual = render(condition.get("value", ""), scope).strip()
    expected = str(condition.get("compare") or "").strip()
    op = condition.get("op", "is_not_empty")
    if op == "equals":
        return actual == expected
    if op == "not_equals":
        return actual != expected
    if op == "contains":
        return expected.lower() in actual.lower()
    if op == "is_empty":
        return actual in ("", "null", "[]", "{}")
    return actual not in ("", "null", "[]", "{}")
