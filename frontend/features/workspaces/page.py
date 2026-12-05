import streamlit as st

from core.i18n import t
from core.ui import call, can
from features.workspaces import api

ROLES = ["agent", "admin", "owner"]


def render() -> None:
    st.title(t("team"))
    members = call(api.list_members) or []
    st.dataframe(
        [{t("name"): m["full_name"], t("email"): m["email"], t("role"): t(f"role_{m['role']}")} for m in members],
        hide_index=True,
        use_container_width=True,
    )

    if not can("members.manage"):
        return
    st.subheader(t("add_member"))
    with st.form("add_member", clear_on_submit=True):
        c1, c2 = st.columns(2)
        full_name = c1.text_input(t("full_name"))
        email = c2.text_input(t("email"))
        password = c1.text_input(t("initial_password"), type="password", help=t("password_help"))
        role = c2.selectbox(t("role"), ROLES, format_func=lambda r: t(f"role_{r}"))
        if st.form_submit_button(t("add"), type="primary"):
            member = call(
                api.add_member, full_name=full_name, email=email, password=password, role=role, success=t("saved")
            )
            if member:
                st.rerun()
