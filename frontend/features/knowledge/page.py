import streamlit as st

from core.i18n import t
from core.ui import call, can, fmt_time
from features.knowledge import api

# Documents in these states are still being indexed in the background; the list refreshes itself.
PENDING = ("uploaded", "processing")
STATUS_COLOR = {"uploaded": "blue", "processing": "orange", "ready": "green", "failed": "red"}
# Staff choose between two levels. "public" behaves like customer_safe today; it is only offered
# for a document that already has it, so editing that document doesn't change it silently.
VISIBILITIES = ("internal", "customer_safe")
VISIBILITY_COLOR = {"internal": "gray", "customer_safe": "violet", "public": "green"}
FILE_TYPES = ["pdf", "docx", "xlsx", "pptx", "html", "htm", "txt", "md", "csv", "json"]


def _tags(raw: str) -> list[str]:
    return [s.strip() for s in raw.split(",") if s.strip()]


def _visibility_select(key: str, current: str = "internal") -> str:
    options = (*VISIBILITIES, current) if current not in VISIBILITIES else VISIBILITIES
    return st.selectbox(
        t("visibility"),
        options,
        index=options.index(current),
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


def _edit_popover(d: dict, column, subjects: dict | None) -> None:
    with column.popover(t("edit")):
        with st.form(f"edit_{d['id']}"):
            title = st.text_input(t("title"), value=d["title"])
            tags = st.text_input(t("tags"), value=", ".join(d["tags"]), help=t("tags_help"))
            visibility = _visibility_select(f"vis_{d['id']}", d.get("visibility", "internal"))
            if d.get("access_restricted"):
                st.caption(t("restricted_stays_internal"))
            if st.form_submit_button(t("save"), type="primary"):
                changes = {"title": title.strip() or d["title"], "tags": _tags(tags), "visibility": visibility}
                if call(api.update_document, d["id"], **changes, success=t("saved")):
                    st.rerun(scope="app")
        if d.get("visibility", "internal") == "internal" and subjects is not None:
            _access_form(d, subjects)


def _access_form(d: dict, subjects: dict) -> None:
    """Restrict a staff-only document to chosen roles and/or members (both optional)."""
    current = {"role_ids": [], "user_ids": []}
    if d.get("access_restricted"):  # unrestricted documents have no grants: skip the call
        current = call(api.get_access, d["id"]) or current
    roles = {r["id"]: r["name"] + ("" if r["is_active"] else f" ({t('inactive')})") for r in subjects["roles"]}
    members = {m["user_id"]: f"{m['full_name']} · {m['email']}" for m in subjects["members"]}
    with st.form(f"access_{d['id']}"):
        st.markdown(f"**{t('access')}**")
        restricted = st.toggle(
            t("restrict_access"), value=d.get("access_restricted", False), help=t("restrict_access_help")
        )
        role_ids = st.multiselect(
            t("access_roles"),
            list(roles),
            default=[r for r in current["role_ids"] if r in roles],
            format_func=roles.get,
            placeholder=t("access_nobody_else"),
        )
        user_ids = st.multiselect(
            t("access_members"),
            list(members),
            default=[u for u in current["user_ids"] if u in members],
            format_func=members.get,
            placeholder=t("access_nobody_else"),
        )
        if st.form_submit_button(t("save_access")):
            if call(api.set_access, d["id"], restricted, role_ids, user_ids, success=t("saved")):
                st.rerun(scope="app")


def _document_row(d: dict, admin: bool, subjects: dict | None = None) -> None:
    c1, c2, c3, c4 = st.columns([6, 1, 1, 1], vertical_alignment="center")
    status = d["status"]
    visibility = d.get("visibility", "internal")
    c1.markdown(
        f"**{d['title']}** · :{STATUS_COLOR.get(status, 'gray')}[{t(f'doc_status_{status}')}]"
        f" · :{VISIBILITY_COLOR[visibility]}-badge[{t(f'visibility_{visibility}')}]"
        f"{' · :orange-badge[🔒 ' + t('restricted') + ']' if d.get('access_restricted') else ''}  \n"
        f"{d['source_filename'] or d['mime_type']} · {d['char_count']:,} {t('chars')} · "
        f"{', '.join(d['tags']) or '—'} · {fmt_time(d['created_at'])}"
    )
    if d.get("error"):
        c1.caption(f"⚠️ {d['error']}")
    if admin:
        _edit_popover(d, c2, subjects)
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
    # Roles and members for the access editor, loaded once for every row.
    subjects = call(api.access_subjects) if admin and docs else None
    for d in docs:
        _document_row(d, admin, subjects)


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


NO_DOCUMENT = {"id": None, "title": None}  # a question the knowledge base shouldn't answer


def _ready_documents() -> list[dict]:
    return [d for d in (call(api.list_documents) or []) if d["status"] == "ready"]


def _document_select(label: str, docs: list[dict], key: str, current: str | None = None) -> dict:
    options = [NO_DOCUMENT, *docs]
    index = next((i for i, d in enumerate(options) if d["id"] == current), 0) if current else 1 if docs else 0
    return st.selectbox(
        label,
        options,
        index=index,
        format_func=lambda d: d["title"] or t("no_document"),
        key=key,
        help=t("no_document_help"),
    )


def _facts(raw: str) -> list[str]:
    return [line.strip() for line in raw.splitlines() if line.strip()]


def _save_as_check(entry: dict, docs: list[dict]) -> None:
    with st.popover(t("save_as_check")):
        doc = _document_select(t("expected_document"), docs, key=f"kb_log_doc_{entry['id']}")
        facts = st.text_area(t("expected_facts"), key=f"kb_log_facts_{entry['id']}", help=t("expected_facts_help"))
        if st.button(t("add_eval_case"), key=f"kb_log_save_{entry['id']}"):
            body = {"retrieval_log_id": entry["id"], "expected_document_id": doc["id"], "expected_facts": _facts(facts)}
            call(api.add_eval_case, success=t("eval_case_saved"), **body)


def _log_entry(entry: dict, docs: list[dict] | None) -> None:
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
        if docs is not None:
            _save_as_check(entry, docs)


def _retrieval_log(admin: bool) -> None:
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
    docs = _ready_documents() if admin and entries else None
    for entry in entries:
        _log_entry(entry, docs)


def _settings(admin: bool) -> dict | None:
    settings = call(api.get_settings)
    if not settings:
        return None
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
    return settings


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


def _eval_results(run: dict) -> None:
    cols = st.columns(5)
    cols[0].metric(t("hit_at_1"), _pct(run["hit_at_1"]))
    cols[1].metric(t("hit_at_k", k=run["top_k"]), _pct(run["hit_at_k"]))
    cols[2].metric("MRR", f"{run['mrr']:.2f}")
    cols[3].metric(t("no_answer_rate"), _pct(run["no_answer_rate"]), help=t("no_answer_rate_help"))
    if run["mode"] == "answer":
        cols[4].metric(
            t("answer_pass_rate"), _pct(run["answer_pass_rate"]), help=t("fact_recall", value=_pct(run["fact_recall"]))
        )
    for r in run["results"]:
        if r["expected_document_id"]:
            ok = r["rank"] == 1
            outcome = t("rank_n", n=r["rank"]) if r["rank"] else t("not_found")
            target = r["expected_document_title"]
        else:
            ok = not r["returned"]
            outcome = t("correctly_empty") if ok else t("should_be_empty")
            target = t("no_document")
        if r.get("passed") is not None:
            ok = ok and r["passed"]
        mark = "✅" if ok else ("🟡" if r["rank"] or r.get("passed") else "❌")
        with st.expander(f"{mark} {r['question']} → {target} · {outcome}"):
            st.caption(f"{t('returned')}: {', '.join(r['returned']) or t('no_results')}")
            if r.get("answer") is not None:
                st.markdown(f"**{t('answer')}:** {r['answer']}")
                for f in r.get("facts") or []:
                    st.markdown(f"{'✅' if f['present'] else '❌'} {f['fact']}")
                if r.get("note"):
                    st.caption(r["note"])


def _tuning(settings: dict, admin: bool) -> None:
    current = settings["rerank_min_score"]
    default = settings["default_rerank_min_score"]
    st.caption(t("rerank_cutoff_now", value=current if current is not None else default))
    if not settings["reranker_enabled"]:
        st.caption(t("tuning_needs_reranker"))
        return
    if st.button(t("tune")):
        st.session_state["kb_tune"] = call(api.tune_evals)
    tuned = st.session_state.get("kb_tune")
    if not tuned:
        return
    for warning in tuned["warnings"]:
        st.warning(t(f"tune_warning_{warning}"))
    st.dataframe(
        [
            {
                t("cutoff"): row["min_score"],
                t("hit_at_k", k=""): _pct(row["hit_at_k"]),
                t("hit_at_1"): _pct(row["hit_at_1"]),
                t("no_answer_rate"): _pct(row["no_answer_rate"]),
                t("tune_score"): row["score"],
            }
            for row in tuned["rows"]
        ],
        hide_index=True,
    )
    st.markdown(t("recommended_cutoff", value=tuned["recommended"]))
    if admin:
        c1, c2 = st.columns(2)
        if c1.button(t("apply_cutoff"), type="primary"):
            if call(api.update_settings, rerank_min_score=tuned["recommended"], success=t("saved")):
                st.session_state.pop("kb_tune", None)
                st.rerun()
        if current is not None and c2.button(t("reset_cutoff")):
            if call(api.update_settings, rerank_min_score=None, success=t("saved")):
                st.rerun()


def _eval_case_row(case: dict, admin: bool, docs: list[dict]) -> None:
    target = case["expected_document_title"] or t("no_document")
    left, mid, right = st.columns([6, 1, 1])
    facts = case.get("expected_facts") or []
    left.markdown(f"**{case['question']}** → {target}" + (f"  \n{t('facts_n', n=len(facts))}" if facts else ""))
    if not admin:
        return
    with mid.popover("✏️"):
        doc = _document_select(
            t("expected_document"), docs, key=f"kb_eval_doc_{case['id']}", current=case["expected_document_id"]
        )
        raw = st.text_area(
            t("expected_facts"), "\n".join(facts), key=f"kb_eval_facts_{case['id']}", help=t("expected_facts_help")
        )
        if st.button(t("save"), key=f"kb_eval_save_{case['id']}"):
            if call(api.update_eval_case, case["id"], expected_document_id=doc["id"], expected_facts=_facts(raw)):
                st.rerun()
    if right.button("🗑", key=f"kb_eval_del_{case['id']}", help=t("delete")):
        call(api.delete_eval_case, case["id"])
        st.rerun()


def _evals(admin: bool, settings: dict | None) -> None:
    st.subheader(t("evals"))
    st.caption(t("evals_help"))
    cases = call(api.list_eval_cases) or []
    docs = _ready_documents() if admin else []
    if admin:
        with st.form("kb_eval_add", clear_on_submit=True):
            question = st.text_input(t("eval_question"))
            doc = _document_select(t("expected_document"), docs, key="kb_eval_add_doc")
            facts = st.text_area(t("expected_facts"), help=t("expected_facts_help"))
            if st.form_submit_button(t("add_eval_case")) and question.strip():
                body = {
                    "question": question.strip(),
                    "expected_document_id": doc["id"],
                    "expected_facts": _facts(facts),
                }
                if call(api.add_eval_case, **body):
                    st.rerun()
    if not cases:
        st.caption(t("no_eval_cases"))
        return
    for case in cases:
        _eval_case_row(case, admin, docs)

    c1, c2 = st.columns(2)
    audience = c1.radio(
        t("search_as"),
        ("customer", "staff"),
        format_func=lambda a: t(f"audience_{a}"),
        horizontal=True,
        key="kb_eval_as",
    )
    mode = c2.radio(
        t("eval_mode"),
        ("retrieval", "answer"),
        format_func=lambda m: t(f"eval_mode_{m}"),
        horizontal=True,
        key="kb_eval_mode",
        help=t("eval_mode_help"),
    )
    if st.button(t("run_evals"), type="primary"):
        st.session_state["kb_eval_run"] = call(api.run_evals, audience, mode)
    if st.session_state.get("kb_eval_run"):
        _eval_results(st.session_state["kb_eval_run"])
    if settings:
        st.markdown(f"**{t('rerank_cutoff')}**")
        _tuning(settings, admin)


def render() -> None:
    st.title(t("knowledge"))
    admin = can("knowledge.manage")
    if admin:
        _add_forms()
    else:
        st.info(t("admin_only_edit"))
    settings = _settings(admin)
    _documents(admin)
    _search()
    _evals(admin, settings)
    _retrieval_log(admin)
