"""Subagents: a list on the left; the selected subagent on the right with Setup (what the main AI
reads, instructions, arguments, model, limits, publishing), Tools (which tools it may use) and
Preview (run it once). Same master-detail layout as the Tools page. Backend: app/features/subagents."""

import json

import pandas as pd
import streamlit as st

from core.i18n import t
from core.ui import call, can
from features.subagents import api

_SELECTED = "sub_selected"  # session key: a subagent id, "new", or None
_RESULT = "sub_preview_result"  # session key: {"id": subagent id, "result": {...}}
USE_CASES = ["customer", "staff"]
EFFORTS = [None, "low", "medium", "high", "xhigh", "max"]
SOURCES = ["builtin", "mcp", "api"]


def _deleted(subagent_id: str) -> bool:
    """The delete endpoint answers 204 (None), and `call` returns None on errors too."""
    api.delete_subagent(subagent_id)
    return True


# ---------- list ----------


def _rail(subs: list[dict], manage: bool) -> None:
    st.markdown(f"**{t('sub_rail_title')}**")
    query = st.text_input(
        t("sub_search"), key="sub_search", placeholder=t("sub_search"), label_visibility="collapsed"
    ).strip()
    if manage and st.button(f"＋ {t('sub_new')}", use_container_width=True):
        st.session_state[_SELECTED] = "new"
        st.rerun()
    if not subs:
        st.caption(t("sub_none"))
        return
    shown = [s for s in subs if query.lower() in f"{s['display_name']} {s['name']}".lower()]
    if not shown:
        st.caption(t("sub_no_match"))
    for s in shown:
        dot = "🟢" if s["published"] else "⚪"
        label = f"{dot} {s['display_name']}  ·  {len(s['tool_names'])}"
        kind = "primary" if st.session_state.get(_SELECTED) == s["id"] else "secondary"
        if st.button(label, key=f"sub_pick_{s['id']}", use_container_width=True, type=kind):
            st.session_state[_SELECTED] = s["id"]
            st.rerun()
    st.caption(t("sub_counts_hint"))


def _new() -> None:
    st.subheader(t("sub_create_title"))
    st.caption(t("sub_create_hint"))
    with st.form("sub_new"):
        display_name = st.text_input(t("sub_display_name"), placeholder=t("sub_display_name_placeholder"))
        description = st.text_area(t("sub_description"), height=80, help=t("sub_description_help"))
        instructions = st.text_area(t("sub_instructions"), height=140, help=t("sub_instructions_help"))
        if st.form_submit_button(t("sub_create"), type="primary"):
            body = {"display_name": display_name.strip(), "description": description, "instructions": instructions}
            created = call(api.create_subagent, body, success=t("sub_created"))
            if created:
                st.session_state[_SELECTED] = created["id"]
                st.rerun()


# ---------- setup ----------


def _parameters_editor(key: str, parameters: list[dict], disabled: bool) -> list[dict]:
    columns = ["name", "required", "description"]
    frame = pd.DataFrame(
        [{c: p.get(c, True if c == "required" else "") for c in columns} for p in parameters], columns=columns
    )
    frame["required"] = frame["required"].astype(bool)
    edited = st.data_editor(
        frame,
        key=key,
        num_rows="dynamic",
        use_container_width=True,
        disabled=disabled,
        column_config={
            "name": st.column_config.TextColumn(t("sub_param_name"), required=True, help=t("sub_param_name_help")),
            "required": st.column_config.CheckboxColumn(t("sub_param_required"), default=True),
            "description": st.column_config.TextColumn(t("sub_param_description")),
        },
    )
    out = []
    for row in edited.fillna("").to_dict("records"):
        name = str(row["name"]).strip()
        if name:
            out.append({"name": name, "required": bool(row["required"]), "description": str(row["description"])})
    return out


def _setup(sub: dict, providers: list[str], manage: bool) -> None:
    locked = not manage
    with st.form(f"sub_setup_{sub['id']}"):
        display_name = st.text_input(t("sub_display_name"), value=sub["display_name"], disabled=locked)
        description = st.text_area(
            t("sub_description"), value=sub["description"], height=80, disabled=locked, help=t("sub_description_help")
        )
        instructions = st.text_area(
            t("sub_instructions"),
            value=sub["instructions"],
            height=180,
            disabled=locked,
            help=t("sub_instructions_help"),
        )

        st.markdown(f"**{t('sub_arguments')}**")
        modes = ["forward", "structured"]
        mode = st.radio(
            t("sub_argument_mode"),
            modes,
            index=modes.index(sub["argument_mode"]),
            format_func=lambda m: t(f"sub_mode_{m}"),
            horizontal=True,
            disabled=locked,
            label_visibility="collapsed",
        )
        st.caption(t("sub_parameters_help"))
        parameters = _parameters_editor(f"sub_params_{sub['id']}", sub["parameters"], locked)

        st.markdown(f"**{t('sub_model_title')}**")
        choices = [None, *providers]
        if sub["provider"] and sub["provider"] not in choices:
            choices.append(sub["provider"])  # chosen earlier, no longer set up on the server
        c0, c1, c2 = st.columns(3)
        provider = c0.selectbox(
            t("sub_provider"),
            choices,
            index=choices.index(sub["provider"]),
            format_func=lambda p: t("sub_inherit") if p is None else p,
            disabled=locked,
        )
        model = c1.text_input(t("sub_model"), value=sub["model"] or "", disabled=locked, help=t("sub_model_help"))
        effort = c2.selectbox(
            t("sub_effort"),
            EFFORTS,
            index=EFFORTS.index(sub["effort"]) if sub["effort"] in EFFORTS else 0,
            format_func=lambda e: t("sub_inherit") if e is None else e,
            disabled=locked,
        )
        c3, c4, c5 = st.columns(3)
        max_calls = c3.number_input(
            t("sub_max_tool_calls"),
            1,
            20,
            value=sub["max_tool_calls"],
            disabled=locked,
            help=t("sub_max_tool_calls_help"),
        )
        max_tokens = c4.number_input(
            t("sub_max_output_tokens"),
            0,
            32_000,
            value=sub["max_output_tokens"] or 0,
            step=256,
            disabled=locked,
            help=t("sub_max_output_tokens_help"),
        )
        timeout = c5.number_input(t("sub_timeout"), 5, 300, value=sub["timeout_s"], disabled=locked)

        st.markdown(f"**{t('sub_publishing')}**")
        published = st.toggle(t("sub_published"), value=sub["published"], disabled=locked, help=t("sub_published_help"))
        use_cases = st.multiselect(
            t("sub_use_cases"),
            USE_CASES,
            default=sub["use_cases"],
            format_func=lambda u: t(f"sub_use_case_{u}"),
            disabled=locked,
            help=t("sub_use_cases_help"),
        )
        if manage and st.form_submit_button(t("sub_save"), type="primary"):
            changes = {
                "display_name": display_name.strip(),
                "description": description,
                "instructions": instructions,
                "argument_mode": mode,
                "parameters": parameters,
                "provider": provider,
                "model": model.strip() or None,
                "effort": effort,
                "max_tool_calls": int(max_calls),
                "max_output_tokens": int(max_tokens) or None,
                "timeout_s": int(timeout),
                "published": published,
                "use_cases": use_cases,
            }
            if call(api.update_subagent, sub["id"], changes, success=t("sub_saved")):
                st.rerun()

    if manage:
        with st.expander(f"⚠️ {t('sub_danger_zone')}"):
            st.caption(t("sub_delete_help"))
            sure = st.checkbox(t("sub_delete_confirm"), key=f"sub_delete_sure_{sub['id']}")
            if st.button(t("sub_delete"), key=f"sub_delete_{sub['id']}", disabled=not sure, type="primary"):
                if call(_deleted, sub["id"], success=t("sub_deleted")):
                    st.session_state[_SELECTED] = None
                    st.rerun()


# ---------- tools ----------


def _tools(sub: dict, catalog: list[dict], manage: bool) -> None:
    st.caption(t("sub_tools_help"))
    if not catalog:
        st.info(t("sub_no_catalog"))
        return
    mine = set(sub["tool_names"])
    free = [c for c in catalog if c["assigned_to"] in (None, sub["id"])]
    key = lambda name: f"sub_tool_{sub['id']}_{name}"  # noqa: E731
    for c in catalog:
        st.session_state.setdefault(key(c["name"]), c["name"] in mine)

    def pick_all() -> None:
        on = st.session_state[f"sub_tools_all_{sub['id']}"]
        for c in free:
            st.session_state[key(c["name"])] = on

    if manage:
        st.checkbox(
            t("sub_select_all", count=len(free)),
            key=f"sub_tools_all_{sub['id']}",
            value=bool(free) and all(c["name"] in mine for c in free),
            on_change=pick_all,
        )
    for source in SOURCES:
        group = [c for c in catalog if c["source"] == source]
        if not group:
            continue
        st.markdown(f"**{t(f'sub_source_{source}')}**")
        for c in group:
            taken = c["assigned_to"] not in (None, sub["id"])
            where = " · ".join(t(f"sub_use_case_{u}") for u in c["use_cases"])
            badges = f" · :orange-badge[{t('sub_write_tool')}]" if not c["read_only"] else ""
            if taken:
                badges += f" · :gray-badge[{t('sub_assigned_to', name=c['assigned_to_name'])}]"
            st.checkbox(
                f"`{c['name']}` · {where}{badges}",
                key=key(c["name"]),
                disabled=taken or not manage,
                help=c["description"][:500],
            )
            missing = [u for u in sub["use_cases"] if u not in c["use_cases"]]
            if st.session_state[key(c["name"])] and missing and not taken:
                st.caption("　" + t("sub_tool_wont_run", where=", ".join(t(f"sub_use_case_{u}") for u in missing)))
    if manage and st.button(t("sub_save_tools"), key=f"sub_save_tools_{sub['id']}", type="primary"):
        chosen = [
            c["name"] for c in catalog if st.session_state.get(key(c["name"])) and c["assigned_to"] in (None, sub["id"])
        ]
        if call(api.update_subagent, sub["id"], {"tool_names": chosen}, success=t("sub_saved")):
            st.rerun()


# ---------- preview ----------


def _preview(sub: dict, manage: bool) -> None:
    st.caption(t("sub_preview_help"))
    if not manage:
        st.info(t("sub_preview_needs_manage"))
        return
    with st.form(f"sub_preview_{sub['id']}"):
        if sub["argument_mode"] == "structured":
            values = {}
            for p in sub["parameters"]:
                label = p["name"] + ("" if p["required"] else f" ({t('sub_optional')})")
                values[p["name"]] = st.text_input(label, help=p.get("description") or None)
            arguments = {
                p["name"]: values[p["name"]] if values[p["name"]] or p["required"] else None for p in sub["parameters"]
            }
        else:
            arguments = {"request": st.text_area(t("sub_request"), placeholder=t("sub_request_placeholder"))}
        if st.form_submit_button(f"▶ {t('sub_run')}", type="primary"):
            with st.spinner(t("sub_running")):
                result = call(api.preview_subagent, sub["id"], arguments)
            if result is not None:
                st.session_state[_RESULT] = {"id": sub["id"], "result": result}
    saved = st.session_state.get(_RESULT)
    if saved and saved["id"] == sub["id"]:
        _result(saved["result"])


def _result(r: dict) -> None:
    st.caption(
        t(
            "sub_run_stats",
            status=r["status"],
            model=r["model"] or "-",
            tokens=r["billed_tokens"],
            seconds=f"{r['duration_ms'] / 1000:.1f}",
        )
    )
    if r["ok"]:
        st.markdown(f"**{t('sub_answer')}**")
        st.write(r["answer"])
        if r["findings"]:
            st.markdown(f"**{t('sub_findings')}**")
            st.dataframe(r["findings"], hide_index=True, use_container_width=True)
        for title, items in ((t("sub_conflicts"), r["conflicts"]), (t("sub_gaps"), r["gaps"])):
            if items:
                st.markdown(f"**{title}**")
                st.markdown("\n".join(f"- {i}" for i in items))
    else:
        st.error(r["error"] or r["status"])
        if r["partial_results"]:
            st.markdown(f"**{t('sub_partial_results')}**")
            st.json(r["partial_results"], expanded=False)
    if r["tool_calls"]:
        st.markdown(f"**{t('sub_tool_calls')}**")
        st.dataframe(
            [
                {
                    t("sub_col_tool"): c["tool"],
                    t("sub_col_input"): json.dumps(c["input"], ensure_ascii=False),
                    t("sub_col_ok"): "✓" if c["ok"] else f"✗ {c.get('error') or ''}",
                }
                for c in r["tool_calls"]
            ],
            hide_index=True,
            use_container_width=True,
        )


# ---------- page ----------


def _detail(sub: dict, catalog: list[dict], providers: list[str], manage: bool) -> None:
    status = t("sub_status_published") if sub["published"] else t("sub_status_draft")
    st.subheader(sub["display_name"])
    badges = f"`{sub['name']}` · {status} · " + " · ".join(t(f"sub_use_case_{u}") for u in sub["use_cases"])
    if not sub["read_only"]:
        badges += f" · :orange-badge[{t('sub_write_tool')}]"
    st.markdown(badges)
    for w in sub["warnings"]:
        st.warning(w, icon="⚠️")
    setup, tools, preview = st.tabs(
        [f"⚙️ {t('sub_tab_setup')}", f"🧰 {t('sub_tab_tools')} ({len(sub['tool_names'])})", f"▶ {t('sub_tab_preview')}"]
    )
    with setup:
        _setup(sub, providers, manage)
    with tools:
        _tools(sub, catalog, manage)
    with preview:
        _preview(sub, manage)


def render() -> None:
    st.title(t("subagents"))
    st.caption(t("subagents_subtitle"))
    manage = can("subagents.manage")
    if not manage:
        st.info(t("sub_read_only"))
    subs = call(api.list_subagents) or []
    left, right = st.columns([1, 3])
    with left:
        _rail(subs, manage)
    with right:
        selected = st.session_state.get(_SELECTED)
        if selected == "new" and manage:
            _new()
            return
        sub = next((s for s in subs if s["id"] == selected), None)
        if sub is None:
            st.info(t("sub_empty_state") if not subs else t("sub_select"))
            return
        catalog = call(api.tool_catalog) or []
        providers = (call(api.ai_settings) or {}).get("providers", [])
        _detail(sub, catalog, providers, manage)
