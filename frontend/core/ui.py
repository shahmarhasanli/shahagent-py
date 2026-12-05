"""Small UI helpers shared by feature pages."""

import streamlit as st

from core import api
from core.i18n import t


def is_admin() -> bool:
    ws_id = st.session_state.get("workspace_id")
    role = next((w["role"] for w in st.session_state.get("workspaces", []) if w["id"] == ws_id), None)
    return role in ("owner", "admin")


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
