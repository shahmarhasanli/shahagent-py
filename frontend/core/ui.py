"""Small UI helpers shared by feature pages."""

import time

import streamlit as st

from core import api
from core.i18n import t

_PERMISSIONS_TTL = 30  # seconds; role changes reach the UI within this (the API checks every call)


def permissions() -> frozenset[str]:
    """The signed-in member's permissions in the selected workspace (from GET /workspace).
    Only decides what the UI shows: the API enforces them on every call."""
    ws_id = st.session_state.get("workspace_id")
    if not ws_id:
        return frozenset()
    cache = st.session_state.setdefault("permissions", {})
    fetched_at, codes = cache.get(ws_id, (0.0, frozenset()))
    if time.monotonic() - fetched_at > _PERMISSIONS_TTL:
        try:
            codes = frozenset(api.get("/workspace").get("permissions", []))
        except api.ApiError:
            codes = frozenset()
        cache[ws_id] = (time.monotonic(), codes)
    return codes


def can(permission: str) -> bool:
    return permission in permissions()


def access_form(
    key: str,
    subjects: dict,
    *,
    restricted: bool,
    role_ids: list[str],
    user_ids: list[str],
    title: str,
    toggle_label: str,
    toggle_help: str,
) -> tuple[bool, list[str], list[str]] | None:
    """Restrict something (a document, an AI tool) to chosen roles and/or members, both optional.
    `subjects`: {"roles": [{id, name, is_active}], "members": [{user_id, full_name, email}]}.
    Returns (restricted, role ids, user ids) when saved."""
    roles = {r["id"]: r["name"] + ("" if r["is_active"] else f" ({t('inactive')})") for r in subjects["roles"]}
    members = {m["user_id"]: f"{m['full_name']} · {m['email']}" for m in subjects["members"]}
    with st.form(key):
        st.markdown(f"**{title}**")
        on = st.toggle(toggle_label, value=restricted, help=toggle_help)
        chosen_roles = st.multiselect(
            t("access_roles"),
            list(roles),
            default=[r for r in role_ids if r in roles],
            format_func=roles.get,
            placeholder=t("access_nobody_else"),
        )
        chosen_users = st.multiselect(
            t("access_members"),
            list(members),
            default=[u for u in user_ids if u in members],
            format_func=members.get,
            placeholder=t("access_nobody_else"),
        )
        if st.form_submit_button(t("save_access")):
            return on, chosen_roles, chosen_users
    return None


def call(fn, *args, success: str | None = None, **kwargs):
    """Run an API call, show its error inline, and return the result (or None on error)."""
    try:
        result = fn(*args, **kwargs)
    except api.ApiError as e:
        if e.status == 401:
            st.rerun()
        st.error(t("error_prefix", detail=e.detail))
        return None
    if success:
        st.toast(success)
    return result


def fmt_time(iso: str | None) -> str:
    return (iso or "")[:16].replace("T", " ")
