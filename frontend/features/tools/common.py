"""Pieces the MCP servers and API tools tabs share."""

import streamlit as st

from core.i18n import t
from core.ui import access_form, call
from features.tools import api

USE_CASES = ["customer", "staff"]
AUTH_TYPES = ["none", "bearer", "api_key", "basic"]


def access(tool: dict, subjects: dict | None) -> None:
    """Who on the team may use a staff tool in suggested replies (ai.manage)."""
    if subjects is None:
        return
    saved = access_form(
        f"tool_access_{tool['name']}",
        subjects,
        restricted=tool["restricted"],
        role_ids=tool["role_ids"],
        user_ids=tool["user_ids"],
        title=t("tool_access"),
        toggle_label=t("restrict_tool"),
        toggle_help=t("restrict_tool_help"),
    )
    if saved and call(api.set_tool_access, tool["name"], *saved, success=t("saved")):
        st.rerun()


def deleted(delete, item_id: str) -> bool:
    """Delete endpoints answer 204 (None), and `call` returns None on errors too: True on success."""
    delete(item_id)
    return True


def status_dot(item: dict) -> str:
    if item["last_error"]:
        return "🔴"
    return "🟢" if item["last_test_at"] else "⚪"


def sample_arguments(schema: dict) -> dict:
    """A starting point for the test panel: each property with an empty value of its type."""
    blank = {"string": "", "integer": 0, "number": 0, "boolean": False, "array": [], "object": {}}
    out = {}
    for key, spec in (schema.get("properties") or {}).items():
        kind = spec.get("type", "string") if isinstance(spec, dict) else "string"
        out[key] = blank.get(kind[0] if isinstance(kind, list) else kind, None)
    return out


def auth_fields(current: dict | None, types: list[str] = AUTH_TYPES) -> dict:
    """Authentication inputs of a server or connection: auth type, header name, credential."""
    current = current or {}
    auth = st.selectbox(
        t("conn_auth_type"),
        types,
        index=types.index(current.get("auth_type", "none")),
        format_func=lambda a: t(f"conn_auth_{a}"),
    )
    header = st.text_input(
        t("conn_auth_header"),
        value=current.get("auth_header_name") or "",
        placeholder="X-API-Key",
        help=t("conn_auth_header_help"),
    )
    keep = bool(current.get("has_credential"))
    credential = st.text_input(
        t("conn_credential"),
        type="password",
        placeholder=t("conn_credential_keep") if keep else t("conn_credential_placeholder"),
        help=t("conn_credential_help"),
    )
    return {"auth_type": auth, "auth_header_name": header.strip() or None, "credential": credential or None}


def tool_rules() -> tuple[dict[str, dict], dict | None]:
    """Access rules of the workspace's tools by name, and the roles and members to grant (ai.manage)."""
    from core.ui import can

    if not can("ai.manage"):
        return {}, None
    return {r["name"]: r for r in call(api.list_tools) or []}, call(api.access_subjects)
