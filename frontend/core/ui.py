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
