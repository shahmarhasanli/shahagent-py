import streamlit as st

from core.i18n import t
from core.ui import call, fmt_time, is_admin
from features.knowledge import api

# Documents in these states are still being indexed in the background; the list refreshes itself.
PENDING = ("uploaded", "processing")
STATUS_COLOR = {"uploaded": "blue", "processing": "orange", "ready": "green", "failed": "red"}
VISIBILITIES = ("customer_safe", "public", "internal")
VISIBILITY_COLOR = {"internal": "gray", "customer_safe": "violet", "public": "green"}
FILE_TYPES = ["pdf", "docx", "xlsx", "pptx", "html", "htm", "txt", "md", "csv", "json"]


def _tags(raw: str) -> list[str]:
    return [s.strip() for s in raw.split(",") if s.strip()]


def _visibility_select(key: str, current: str = "customer_safe") -> str:
    return st.selectbox(
        t("visibility"),
        VISIBILITIES,
        index=VISIBILITIES.index(current),
        format_func=lambda v: t(f"visibility_{v}"),
        help=t("visibility_help"),
        key=key,
    )


def _add_forms() -> None:
    text_tab, upload_tab = st.tabs([t("add_text"), t("upload_file")])
    with text_tab, st.form("kb_text", clear_on_submit=True):
        title = st.text_input(t("title"))
        content = st.text_area(t("content"), height=200)
        tags = st.text_input(t("tags"), help=t("tags_help"))
        visibility = _visibility_select("t_visibility")
        if st.form_submit_button(t("add"), type="primary"):
            if call(api.add_text_document, title, content, _tags(tags), visibility, success=t("queued_for_indexing")):
                st.rerun()
    with upload_tab, st.form("kb_upload", clear_on_submit=True):
        file = st.file_uploader(t("file"), type=FILE_TYPES, help=t("file_help"))
        u_title = st.text_input(t("title_optional"))
        u_tags = st.text_input(t("tags"), help=t("tags_help"), key="u_tags")
        u_visibility = _visibility_select("u_visibility")
        if st.form_submit_button(t("upload"), type="primary") and file is not None:
            doc = call(
                api.upload_document,
                file.name,
                file.getvalue(),
                file.type,
                u_title or None,
                _tags(u_tags),
                u_visibility,
                success=t("queued_for_indexing"),
            )
            if doc:
                st.rerun()


def _edit_popover(d: dict, column) -> None:
    with column.popover(t("edit")), st.form(f"edit_{d['id']}"):
        title = st.text_input(t("title"), value=d["title"])
        tags = st.text_input(t("tags"), value=", ".join(d["tags"]), help=t("tags_help"))
        visibility = _visibility_select(f"vis_{d['id']}", d.get("visibility", "customer_safe"))
        if st.form_submit_button(t("save"), type="primary"):
            changes = {"title": title.strip() or d["title"], "tags": _tags(tags), "visibility": visibility}
            if call(api.update_document, d["id"], **changes, success=t("saved")):
                st.rerun(scope="app")


def _document_row(d: dict, admin: bool) -> None:
    c1, c2, c3, c4 = st.columns([6, 1, 1, 1], vertical_alignment="center")
    status = d["status"]
    visibility = d.get("visibility", "customer_safe")
    c1.markdown(
        f"**{d['title']}** · :{STATUS_COLOR.get(status, 'gray')}[{t(f'doc_status_{status}')}]"
        f" · :{VISIBILITY_COLOR[visibility]}-badge[{t(f'visibility_{visibility}')}]  \n"
        f"{d['source_filename'] or d['mime_type']} · {d['char_count']:,} {t('chars')} · "
        f"{', '.join(d['tags']) or '—'} · {fmt_time(d['created_at'])}"
    )
    if d.get("error"):
        c1.caption(f"⚠️ {d['error']}")
    if admin:
        _edit_popover(d, c2)
    if admin and d.get("can_reprocess") and status not in PENDING:
        if c3.button(t("reprocess"), key=f"re_{d['id']}"):
            call(api.reprocess_document, d["id"], success=t("queued_for_indexing"))
            st.rerun(scope="app")
    if admin and c4.button(t("delete"), key=f"del_{d['id']}"):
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
    audience = st.radio(
        t("search_as"),
        ("staff", "customer"),
        format_func=lambda a: t(f"audience_{a}"),
        horizontal=True,
        help=t("search_as_help"),
    )
    if not q:
        return
    hits = call(api.search, q, audience) or []
    if not hits:
        st.caption(t("no_results"))
    for h in hits:
        with st.container(border=True):
            source = [h["document_title"]]
            if h.get("heading_path"):
                source.append(h["heading_path"])
            if h.get("page_start"):
                end = h.get("page_end") or h["page_start"]
                pages = str(h["page_start"]) if end == h["page_start"] else f"{h['page_start']}–{end}"
                source.append(f"{t('page')} {pages}")
            st.caption(f"{' · '.join(source)} · {t('score')} {h['score']:.2f}")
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
