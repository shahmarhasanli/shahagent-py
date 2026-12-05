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


def _pages(start: int | None, end: int | None) -> str | None:
    if not start:
        return None
    end = end or start
    return f"{t('page')} {start}" if end == start else f"{t('page')} {start}–{end}"


def _search() -> None:
    st.subheader(t("test_search"))
    q = st.text_input(t("search"), placeholder=t("kb_search_placeholder"))
    with st.expander(t("other_phrasings")):
        st.caption(t("other_phrasings_help"))
        extra = [st.text_input(t("phrasing_n", n=n), key=f"kb_phrasing_{n}") for n in (2, 3)]
    audience = st.radio(
        t("search_as"),
        ("staff", "customer"),
        format_func=lambda a: t(f"audience_{a}"),
        horizontal=True,
        help=t("search_as_help"),
    )
    if not q:
        return
    hits = call(api.search, [q, *[e for e in extra if e.strip()]], audience) or []
    if not hits:
        st.caption(t("no_results"))
    for h in hits:
        with st.container(border=True):
            source = [h["document_title"], h.get("heading_path"), _pages(h.get("page_start"), h.get("page_end"))]
            source = [part for part in source if part]
            st.caption(f"{' · '.join(source)} · {t('score')} {h['score']:.2f}")
            st.write(h["text"])


def _log_entry(entry: dict) -> None:
    results = entry["results"]
    top = results[0]["document_title"] if results else t("no_results")
    flags = [t(f"source_{entry['source']}"), t(f"audience_{entry['audience']}")]
    if entry["reranked"]:
        flags.append(t("reranked"))
    label = f"{fmt_time(entry['created_at'])} · {' / '.join(entry['queries'])} → {len(results)} · {top}"
    with st.expander(label):
        st.caption(f"{' · '.join(flags)} · {entry['total_ms']} ms")
        if entry.get("error"):
            st.caption(f"⚠️ {entry['error']}")
        timings = " → ".join(
            f"{s['name']} {s['ms']} ms" + "".join(f" · {k} {v}" for k, v in s.items() if k not in ("name", "ms"))
            for s in entry["stages"]
        )
        st.caption(f"{t('stages')}: {timings}")
        for r in results:
            where = [r.get("heading_path"), _pages(r.get("page_start"), r.get("page_end"))]
            detail = " · ".join(part for part in where if part)
            st.markdown(
                f"- **{r['document_title']}**{f' · {detail}' if detail else ''} · {t('score')} {r['score']:.2f}"
            )


def _retrieval_log() -> None:
    st.subheader(t("recent_searches"))
    st.caption(t("recent_searches_help"))
    source = st.radio(
        t("show"),
        (None, "ai", "staff_search"),
        format_func=lambda s: t("all") if s is None else t(f"source_{s}"),
        horizontal=True,
        key="kb_log_source",
    )
    entries = call(api.retrieval_logs, source) or []
    if not entries:
        st.caption(t("no_searches"))
    for entry in entries:
        _log_entry(entry)


def _settings(admin: bool) -> None:
    settings = call(api.get_settings)
    if not settings:
        return
    on = st.toggle(
        t("contextual_retrieval"),
        value=settings["contextual_retrieval"],
        disabled=not admin,
        help=t("contextual_retrieval_help", model=settings["context_model"]),
        key="kb_contextual",
    )
    if on != settings["contextual_retrieval"]:
        result = call(api.update_settings, contextual_retrieval=on)
        if result:
            st.toast(t("reindex_queued", n=result["queued_documents"]))
            st.rerun()


def _eval_results(run: dict) -> None:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(t("eval_cases"), run["cases"])
    c2.metric(t("hit_at_1"), f"{run['hit_at_1']:.0%}")
    c3.metric(t("hit_at_k", k=run["top_k"]), f"{run['hit_at_k']:.0%}")
    c4.metric("MRR", f"{run['mrr']:.2f}")
    for r in run["results"]:
        mark = "✅" if r["rank"] == 1 else ("🟡" if r["rank"] else "❌")
        rank = t("rank_n", n=r["rank"]) if r["rank"] else t("not_found")
        returned = ", ".join(r["returned"]) or t("no_results")
        st.markdown(f"{mark} **{r['question']}** → {r['expected_document_title']} · {rank}")
        st.caption(f"{t('returned')}: {returned}")


def _evals(admin: bool) -> None:
    st.subheader(t("evals"))
    st.caption(t("evals_help"))
    cases = call(api.list_eval_cases) or []
    if admin:
        docs = [d for d in (call(api.list_documents) or []) if d["status"] == "ready"]
        with st.form("kb_eval_add", clear_on_submit=True):
            question = st.text_input(t("eval_question"))
            doc = st.selectbox(t("expected_document"), docs, format_func=lambda d: d["title"])
            if st.form_submit_button(t("add_eval_case")) and question.strip() and doc:
                if call(api.add_eval_case, question.strip(), doc["id"]):
                    st.rerun()
    if not cases:
        st.caption(t("no_eval_cases"))
        return
    for case in cases:
        left, right = st.columns([6, 1])
        left.markdown(f"**{case['question']}** → {case['expected_document_title']}")
        if admin and right.button("🗑", key=f"kb_eval_del_{case['id']}", help=t("delete")):
            call(api.delete_eval_case, case["id"])
            st.rerun()
    audience = st.radio(
        t("search_as"),
        ("customer", "staff"),
        format_func=lambda a: t(f"audience_{a}"),
        horizontal=True,
        key="kb_eval_as",
    )
    if st.button(t("run_evals"), type="primary"):
        st.session_state["kb_eval_run"] = call(api.run_evals, audience)
    if st.session_state.get("kb_eval_run"):
        _eval_results(st.session_state["kb_eval_run"])


def render() -> None:
    st.title(t("knowledge"))
    admin = is_admin()
    if admin:
        _add_forms()
    else:
        st.info(t("admin_only_edit"))
    _settings(admin)
    _documents(admin)
    _search()
    _evals(admin)
    _retrieval_log()
