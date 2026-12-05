import streamlit as st

from core.i18n import t
from core.ui import call, can
from features.widget import api


def _widget_form(key: str, w: dict | None = None) -> dict | None:
    w = w or {}
    with st.form(key):
        c1, c2 = st.columns(2)
        name = c1.text_input(t("name"), value=w.get("name", ""))
        brand = c2.text_input(t("brand_name"), value=w.get("brand_name", ""))
        welcome_title = c1.text_input(t("welcome_title"), value=w.get("welcome_title") or "")
        color = c2.color_picker(t("primary_color"), value=w.get("primary_color") or "#2563eb")
        welcome_message = st.text_area(t("welcome_message"), value=w.get("welcome_message") or "")
        origins = st.text_area(
            t("allowed_origins"), value="\n".join(w.get("allowed_origins", [])), help=t("allowed_origins_help")
        )
        require_email = st.checkbox(t("require_email"), value=w.get("require_visitor_email", False))
        enabled = st.checkbox(t("enabled"), value=w.get("is_enabled", True))
        if st.form_submit_button(t("save") if w else t("create"), type="primary"):
            return {
                "name": name,
                "brand_name": brand,
                "welcome_title": welcome_title or None,
                "welcome_message": welcome_message or None,
                "primary_color": color,
                "allowed_origins": [o.strip() for o in origins.splitlines() if o.strip()],
                "require_visitor_email": require_email,
                "is_enabled": enabled,
            }
    return None


def render() -> None:
    st.title(t("widgets"))
    admin = can("widgets.manage")

    if admin:
        with st.expander(t("new_widget")):
            body = _widget_form("new_widget")
            if body and call(api.create_widget, body, success=t("saved")):
                st.rerun()

    widgets = call(api.list_widgets) or []
    if not widgets:
        st.caption(t("no_widgets"))
    for w in widgets:
        with st.container(border=True):
            status = "✅" if w["is_enabled"] else "⏸️"
            st.markdown(f"**{status} {w['name']}** — {w['brand_name']}")
            st.code(w["widget_key"], language=None)
            st.link_button(t("open_demo"), api.demo_url(w["widget_key"]))
            if admin:
                with st.expander(t("edit")):
                    body = _widget_form(f"edit_{w['id']}", w)
                    if body and call(api.update_widget, w["id"], body, success=t("saved")):
                        st.rerun()
