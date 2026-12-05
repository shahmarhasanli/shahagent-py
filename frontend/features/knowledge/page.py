import streamlit as st

from core.i18n import t
from core.ui import call, fmt_time, is_admin
from features.knowledge import api

# Documents in these states are still being indexed in the background; the list refreshes itself.
PENDING = ("uploaded", "processing")
STATUS_COLOR = {"uploaded": "blue", "processing": "orange", "ready": "green", "failed": "red"}


def _tags(raw: str) -> list[str]:
    return [s.strip() for s in raw.split(",") if s.strip()]


def _add_forms() -> None:
    text_tab, upload_tab = st.tabs([t("add_text"), t("upload_file")])
    with text_tab, st.form("kb_text", clear_on_submit=True):
        title = st.text_input(t("title"))
        content = st.text_area(t("content"), height=200)
        tags = st.text_input(t("tags"), help=t("tags_help"))
        if st.form_submit_button(t("add"), type="primary"):
            if call(api.add_text_document, title, content, _tags(tags), success=t("queued_for_indexing")):
                st.rerun()
    with upload_tab, st.form("kb_upload", clear_on_submit=True):
        file = st.file_uploader(t("file"), type=["pdf", "txt", "md", "csv", "json"])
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
                success=t("queued_for_indexing"),
            )
            if doc:
                st.rerun()


def _document_row(d: dict, admin: bool) -> None:
    c1, c2, c3 = st.columns([6, 1, 1], vertical_alignment="center")
    status = d["status"]
    c1.markdown(
        f"**{d['title']}** · :{STATUS_COLOR.get(status, 'gray')}[{t(f'doc_status_{status}')}]  \n"
        f"{d['source_filename'] or d['mime_type']} · {d['char_count']:,} {t('chars')} · "
        f"{', '.join(d['tags']) or '—'} · {fmt_time(d['created_at'])}"
    )
    if d.get("error"):
        c1.caption(f"⚠️ {d['error']}")
    if admin and d.get("can_reprocess") and status not in PENDING:
        if c2.button(t("reprocess"), key=f"re_{d['id']}"):
            call(api.reprocess_document, d["id"], success=t("queued_for_indexing"))
            st.rerun(scope="app")
    if admin and c3.button(t("delete"), key=f"del_{d['id']}"):
        call(api.delete_document, d["id"], success=t("deleted"))
        st.rerun(scope="app")


def _document_list(admin: bool, docs: list[dict] | None = None, polling: bool = False) -> None:
    if docs is None:
        docs = call(api.list_documents) or []
    if polling and not any(d["status"] in PENDING for d in docs):
        st.rerun(scope="app")  # everything finished: stop polling
    if not docs:
        st.caption(t("no_documents"))
    if polling:
        st.caption(t("indexing_hint"))
    for d in docs:
        _document_row(d, admin)


def _documents(admin: bool) -> None:
    st.subheader(t("documents"))
    docs = call(api.list_documents) or []
    if any(d["status"] in PENDING for d in docs):
        # Re-runs just this part every few seconds until indexing finishes.
        st.fragment(run_every="3s")(_document_list)(admin, polling=True)
    else:
        _document_list(admin, docs)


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
