import streamlit as st

from core.i18n import t
from core.ui import call, can, fmt_time
from features.contacts import api


def _contact_fields(c: dict | None = None) -> dict:
    c = c or {}
    c1, c2 = st.columns(2)
    name = c1.text_input(t("name"), value=c.get("name", ""))
    email = c2.text_input(t("email"), value=c.get("email") or "")
    phone = c1.text_input(t("phone"), value=c.get("phone") or "")
    language = c2.text_input(t("language_code"), value=c.get("language") or "", placeholder="en / az")
    notes = st.text_area(t("notes"), value=c.get("notes") or "")
    return {
        "name": name,
        "email": email or None,
        "phone": phone or None,
        "language": language or None,
        "notes": notes or None,
    }


def render() -> None:
    st.title(t("contacts"))
    manager = can("contacts.manage")

    if manager:
        with st.expander(t("add_contact")):
            with st.form("new_contact", clear_on_submit=True):
                body = _contact_fields()
                if st.form_submit_button(t("create"), type="primary"):
                    if call(api.create_contact, body, success=t("saved")):
                        st.rerun()

    q = st.text_input(t("search"), placeholder=t("contact_search_placeholder"))
    contacts = call(api.list_contacts, q or None) or []
    if not contacts:
        st.caption(t("no_contacts"))
        return
    st.dataframe(
        [
            {
                t("name"): c["name"],
                t("email"): c["email"] or "",
                t("phone"): c["phone"] or "",
                t("language_code"): c["language"] or "",
                t("unverified"): ", ".join(c["attributes"].get("unverified_fields", [])),
                t("created"): fmt_time(c["created_at"]),
            }
            for c in contacts
        ],
        hide_index=True,
        use_container_width=True,
    )

    if not manager:
        return
    st.subheader(t("edit_contact"))
    by_id = {c["id"]: c for c in contacts}
    cid = st.selectbox(t("contact"), list(by_id), format_func=lambda i: by_id[i]["name"] or by_id[i]["email"] or i)
    with st.form(f"edit_{cid}"):
        body = _contact_fields(by_id[cid])
        save, remove = st.columns([1, 5])
        if save.form_submit_button(t("save"), type="primary"):
            if call(api.update_contact, cid, body, success=t("saved")):
                st.rerun()
        confirm = remove.checkbox(t("confirm_delete"))
        if remove.form_submit_button(t("delete")) and confirm:
            call(api.delete_contact, cid, success=t("deleted"))
            st.rerun()
