import streamlit as st

from core import api as core_api
from core.i18n import t
from features.auth import api

SESSION_KEYS = ("token", "user", "workspaces", "workspace_id", "selected_conversation", "permissions")


def sign_out() -> None:
    for k in SESSION_KEYS:
        st.session_state.pop(k, None)


def _signed_in(token_out: dict) -> None:
    st.session_state["token"] = token_out["access_token"]
    st.session_state["workspaces"] = token_out["workspaces"]
    if token_out["workspaces"]:
        st.session_state["workspace_id"] = token_out["workspaces"][0]["id"]
    try:
        st.session_state["user"] = api.me()
    except core_api.ApiError:
        st.session_state["user"] = None
    st.rerun()


def render() -> None:
    st.title("ShahAgent")
    login_tab, register_tab = st.tabs([t("sign_in"), t("register")])

    with login_tab, st.form("login"):
        email = st.text_input(t("email"))
        password = st.text_input(t("password"), type="password")
        if st.form_submit_button(t("sign_in"), type="primary"):
            try:
                _signed_in(api.login(email, password))
            except core_api.ApiError as e:
                st.error(t("error_prefix", detail=e.detail))

    with register_tab, st.form("register"):
        full_name = st.text_input(t("full_name"))
        workspace_name = st.text_input(t("workspace_name"))
        r_email = st.text_input(t("email"), key="reg_email")
        r_password = st.text_input(t("password"), type="password", key="reg_password", help=t("password_help"))
        if st.form_submit_button(t("create_account"), type="primary"):
            try:
                _signed_in(
                    api.register(full_name=full_name, workspace_name=workspace_name, email=r_email, password=r_password)
                )
            except core_api.ApiError as e:
                st.error(t("error_prefix", detail=e.detail))
