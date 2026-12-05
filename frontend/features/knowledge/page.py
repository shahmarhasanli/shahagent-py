import streamlit as st

from core.i18n import t
from core.ui import call, fmt_time, is_admin
from features.knowledge import api


def _tags(raw: str) -> list[str]:
    return [s.strip() for s in raw.split(",") if s.strip()]


def _add_forms() -> None:
    text_tab, upload_tab = st.tabs([t("add_text"), t("upload_file")])
    with text_tab, st.form("kb_text", clear_on_submit=True):
        title = st.text_input(t("title"))
        content = st.text_area(t("content"), height=200)
        tags = st.text_input(t("tags"), help=t("tags_help"))
        if st.form_submit_button(t("add"), type="primary"):
            if call(api.add_text_document, title, content, _tags(tags), success=t("saved")):
                st.rerun()
    with upload_tab, st.form("kb_upload", clear_on_submit=True):
        file = st.file_uploader(t("file"), type=["pdf", "txt", "md"])
        u_title = st.text_input(t("title_optional"))
        u_tags = st.text_input(t("tags"), help=t("tags_help"), key="u_tags")
        if st.form_submit_button(t("upload"), type="primary") and file is not None:
            doc = call(
                api.upload_document,
                file.name,
                file.getvalue(),
                file.type,
                u_title or None,
                _tags(u_tags),
                success=t("saved"),
            )
            if doc:
                st.rerun()


def _documents(admin: bool) -> None:
    st.subheader(t("documents"))
    docs = call(api.list_documents) or []
    if not docs:
        st.caption(t("no_documents"))
    for d in docs:
        c1, c2 = st.columns([6, 1], vertical_alignment="center")
        c1.markdown(
            f"**{d['title']}**  \n"
            f"{d['source_filename'] or d['mime_type']} · {d['char_count']:,} {t('chars')} · "
            f"{', '.join(d['tags']) or '—'} · {fmt_time(d['created_at'])}"
        )
        if admin and c2.button(t("delete"), key=f"del_{d['id']}"):
            call(api.delete_document, d["id"], success=t("deleted"))
            st.rerun()


def _search() -> None:
    st.subheader(t("test_search"))
    q = st.text_input(t("search"), placeholder=t("kb_search_placeholder"))
    if not q:
        return
    hits = call(api.search, q) or []
    if not hits:
        st.caption(t("no_results"))
    for h in hits:
        with st.container(border=True):
            st.caption(f"{h['document_title']} · #{h['chunk_index']} · {t('score')} {h['score']:.2f}")
            st.write(h["text"])


def render() -> None:
    st.title(t("knowledge"))
    admin = is_admin()
    if admin:
        _add_forms()
    else:
        st.info(t("admin_only_edit"))
    _documents(admin)
    _search()
