"""ShahAgent staff app (Streamlit). Shell only: sidebar and navigation built from feature slices.

Run the API first, then:
    uv run --group frontend streamlit run frontend/app.py
"""

import importlib

import streamlit as st

from core import api
from core.i18n import LANGUAGES, t
from core.ui import can
from features import FEATURE_PACKAGES
from features.auth import page as auth_page

st.set_page_config(page_title="ShahAgent", page_icon="💬", layout="wide")
st.session_state.setdefault("lang", "en")


def sidebar() -> None:
    with st.sidebar:
        st.selectbox(t("language"), options=list(LANGUAGES), format_func=LANGUAGES.get, key="lang")
        if not st.session_state.get("token"):
            return
        workspaces = st.session_state.get("workspaces", [])
        if workspaces:
            by_id = {w["id"]: w for w in workspaces}
            if st.session_state.get("workspace_id") not in by_id:
                st.session_state["workspace_id"] = workspaces[0]["id"]
            st.selectbox(
                t("workspace"),
                options=list(by_id),
                format_func=lambda i: f"{by_id[i]['name']} ({t('role_' + by_id[i]['role'])})",
                key="workspace_id",
            )
        user = st.session_state.get("user") or {}
        st.caption(f"{user.get('full_name', '')} · {user.get('email', '')}")
        if st.button(t("logout"), use_container_width=True):
            auth_page.sign_out()
            st.rerun()
        st.caption(f"API: {api.API_URL}")


def signed_in_pages() -> list:
    pages = []
    for name in FEATURE_PACKAGES:
        spec = getattr(importlib.import_module(f"features.{name}"), "PAGE", None)
        if spec is None or (spec.permission and not can(spec.permission)):
            continue
        page = importlib.import_module(f"features.{name}.page")
        pages.append(
            st.Page(page.render, title=t(spec.title_key), icon=spec.icon, url_path=spec.url_path, default=spec.default)
        )
    return pages


sidebar()
if st.session_state.get("token"):
    st.navigation(signed_in_pages()).run()
else:
    st.navigation([st.Page(auth_page.render, title=t("sign_in"), icon="🔑", url_path="login")]).run()
