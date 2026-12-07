"""Workflows: a list on the left; the selected workflow on the right with Setup (name, input fields,
output), Steps (AI and tool steps in order) and Run (start a run, watch its steps, history). Same
master-detail layout as Tools and Subagents. Backend: app/features/workflows.

Steps are edited in a draft kept in session state, each with a stable `_uid` so moving a step
doesn't hand its widgets to another one, and saved with one PATCH.
"""

import copy
import json
import uuid

import pandas as pd
import streamlit as st

from core.i18n import t
from core.ui import call, can, fmt_time
from features.workflows import api

_SELECTED = "wf_selected"  # session key: a workflow id, "new", or None
EFFORTS = [None, "low", "medium", "high", "xhigh", "max"]
INPUT_TYPES = ["string", "number", "integer", "boolean", "object"]
OUTPUT_TYPES = ["string", "number", "integer", "boolean", "list"]
OPERATORS = ["equals", "not_equals", "contains", "is_empty", "is_not_empty"]
FINISHED = ("completed", "failed", "cancelled")
STATUS_ICONS = {"completed": "✅", "failed": "❌", "skipped": "⏭", "cancelled": "⏹", "queued": "⏳", "running": "🔄"}


def _deleted(workflow_id: str) -> bool:
    """The delete endpoint answers 204 (None), and `call` returns None on errors too."""
    api.delete_workflow(workflow_id)
    return True


# ---------- list ----------


def _rail(flows: list[dict], manage: bool) -> None:
    st.markdown(f"**{t('wf_rail_title')}**")
    query = st.text_input(
        t("wf_search"), key="wf_search", placeholder=t("wf_search"), label_visibility="collapsed"
    ).strip()
    if manage and st.button(f"＋ {t('wf_new')}", use_container_width=True):
        st.session_state[_SELECTED] = "new"
        st.rerun()
    if not flows:
        st.caption(t("wf_none"))
        return
    shown = [w for w in flows if query.lower() in f"{w['name']} {w['slug']}".lower()]
    if not shown:
        st.caption(t("wf_no_match"))
    for w in shown:
        dot = "🟢" if w["is_active"] else "⚪"
        label = f"{dot} {w['name']}  ·  {len(w['steps'])}"
        kind = "primary" if st.session_state.get(_SELECTED) == w["id"] else "secondary"
        if st.button(label, key=f"wf_pick_{w['id']}", use_container_width=True, type=kind):
            st.session_state[_SELECTED] = w["id"]
            st.rerun()
    st.caption(t("wf_counts_hint"))


def _new() -> None:
    st.subheader(t("wf_create_title"))
    st.caption(t("wf_create_hint"))
    with st.form("wf_new"):
        name = st.text_input(t("wf_name"), placeholder=t("wf_name_placeholder"))
        description = st.text_area(t("wf_description"), height=80)
        if st.form_submit_button(t("wf_create"), type="primary"):
            created = call(
                api.create_workflow, {"name": name.strip(), "description": description}, success=t("wf_created")
            )
            if created:
                st.session_state[_SELECTED] = created["id"]
                st.rerun()


# ---------- setup ----------


def _fields_editor(key: str, fields: list[dict], columns: list[str], types: list[str], disabled: bool) -> list[dict]:
    frame = pd.DataFrame(
        [
            {c: f.get(c, True if c == "required" else ("string" if c == "type" else "")) for c in columns}
            for f in fields
        ],
        columns=columns,
    )
    frame["required"] = frame["required"].astype(bool)
    edited = st.data_editor(
        frame,
        key=key,
        num_rows="dynamic",
        use_container_width=True,
        disabled=disabled,
        column_config={
            "name": st.column_config.TextColumn(t("wf_field_name"), required=True, help=t("wf_field_name_help")),
            "type": st.column_config.SelectboxColumn(t("wf_field_type"), options=types, default="string"),
            "required": st.column_config.CheckboxColumn(t("wf_field_required"), default=True),
            "description": st.column_config.TextColumn(t("wf_field_description")),
        },
    )
    out = []
    for row in edited.fillna("").to_dict("records"):
        name = str(row["name"]).strip()
        if name:
            out.append(
                {
                    "name": name,
                    "type": row["type"] or "string",
                    "required": bool(row["required"]),
                    "description": str(row["description"]),
                }
            )
    return out


def _setup(wf: dict, manage: bool) -> None:
    locked = not manage
    with st.form(f"wf_setup_{wf['id']}"):
        c0, c1 = st.columns([2, 1])
        name = c0.text_input(t("wf_name"), value=wf["name"], disabled=locked)
        slug = c1.text_input(t("wf_slug"), value=wf["slug"], disabled=locked, help=t("wf_slug_help"))
        description = st.text_area(t("wf_description"), value=wf["description"], height=80, disabled=locked)
        st.markdown(f"**{t('wf_input_title')}**")
        st.caption(t("wf_input_help"))
        columns = ["name", "type", "required", "description"]
        fields = _fields_editor(f"wf_inputs_{wf['id']}", wf["input_fields"], columns, INPUT_TYPES, locked)
        st.markdown(f"**{t('wf_output_title')}**")
        output = st.text_area(
            t("wf_output"),
            value=wf["output"],
            height=80,
            disabled=locked,
            placeholder="{{steps.classify.output}}",
            help=t("wf_output_help"),
        )
        c2, c3 = st.columns(2)
        max_seconds = c2.number_input(t("wf_max_run_seconds"), 10, 1500, value=wf["max_run_seconds"], disabled=locked)
        active = c3.toggle(t("wf_active"), value=wf["is_active"], disabled=locked, help=t("wf_active_help"))
        if manage and st.form_submit_button(t("wf_save"), type="primary"):
            changes = {
                "name": name.strip(),
                "slug": slug.strip(),
                "description": description,
                "input_fields": fields,
                "output": output,
                "max_run_seconds": int(max_seconds),
                "is_active": active,
            }
            if call(api.update_workflow, wf["id"], changes, success=t("wf_saved")):
                st.rerun()
    with st.expander(f"🔌 {t('wf_call_title')}"):
        st.caption(t("wf_call_help"))
        body = json.dumps({"input": {f["name"]: "..." for f in wf["input_fields"]}, "wait": 20})
        st.code(
            f"curl -X POST {api.public_api_url()}/workflows/{wf['slug']}/runs \\\n"
            '  -H "Authorization: Bearer sa_..." \\\n'
            '  -H "Content-Type: application/json" \\\n'
            f"  -d '{body}'",
            language="bash",
        )
    if manage:
        with st.expander(f"⚠️ {t('wf_danger_zone')}"):
            st.caption(t("wf_delete_help"))
            sure = st.checkbox(t("wf_delete_confirm"), key=f"wf_delete_sure_{wf['id']}")
            if st.button(t("wf_delete"), key=f"wf_delete_{wf['id']}", disabled=not sure, type="primary"):
                if call(_deleted, wf["id"], success=t("wf_deleted")):
                    st.session_state[_SELECTED] = None
                    st.rerun()


# ---------- steps ----------


def _draft(wf: dict) -> list[dict]:
    """The steps being edited; reset when the saved workflow changes."""
    key = f"wf_draft_{wf['id']}"
    stamp = f"wf_draft_stamp_{wf['id']}"
    if key not in st.session_state or st.session_state.get(stamp) != wf["updated_at"]:
        st.session_state[key] = [{**copy.deepcopy(s), "_uid": uuid.uuid4().hex[:8]} for s in wf["steps"]]
        st.session_state[stamp] = wf["updated_at"]
    return st.session_state[key]


def _references(wf: dict, earlier: list[dict]) -> str:
    refs = [f"`{{{{input.{f['name']}}}}}`" for f in wf["input_fields"]]
    refs += [f"`{{{{steps.{s['key']}.output}}}}`" for s in earlier if s.get("key")]
    return t("wf_references", refs=", ".join(refs)) if refs else t("wf_no_references")


def _argument_text(value: object) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _argument_value(text: str, prop: dict) -> object:
    """What a typed argument means: a template stays text; numbers, booleans and objects are read as
    JSON when they parse; empty means left out."""
    text = text.strip()
    if not text:
        return None
    kinds = prop.get("type", "string")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if "{{" in text or kinds == ["string"] or set(kinds) <= {"string", "null"}:
        return text
    try:
        return json.loads(text)
    except ValueError:
        return text


def _ai_fields(step: dict, uid: str, catalog: dict[str, dict], providers: list[str], locked: bool) -> None:
    step["instructions"] = st.text_area(
        t("wf_instructions"), value=step.get("instructions", ""), key=f"wf_ins_{uid}", height=90, disabled=locked
    )
    step["prompt"] = st.text_area(
        t("wf_prompt"),
        value=step.get("prompt", ""),
        key=f"wf_prompt_{uid}",
        height=110,
        disabled=locked,
        help=t("wf_prompt_help"),
    )
    names = sorted(catalog)
    step["tool_names"] = st.multiselect(
        t("wf_step_tools"),
        names,
        default=[n for n in step.get("tool_names") or [] if n in catalog],
        key=f"wf_tools_{uid}",
        format_func=lambda n: (
            f"{n} · {t('wf_source_' + catalog[n]['source'])}" + ("" if catalog[n]["usable"] else " 🔒")
        ),
        disabled=locked,
        help=t("wf_step_tools_help"),
    )
    choices = [None, *providers]
    if step.get("provider") and step["provider"] not in choices:
        choices.append(step["provider"])
    c0, c1, c2, c3 = st.columns(4)
    step["provider"] = c0.selectbox(
        t("wf_provider"),
        choices,
        index=choices.index(step.get("provider")),
        key=f"wf_prov_{uid}",
        format_func=lambda p: t("wf_inherit") if p is None else p,
        disabled=locked,
    )
    step["model"] = (
        c1.text_input(t("wf_model"), value=step.get("model") or "", key=f"wf_model_{uid}", disabled=locked).strip()
        or None
    )
    step["effort"] = c2.selectbox(
        t("wf_effort"),
        EFFORTS,
        index=EFFORTS.index(step.get("effort")) if step.get("effort") in EFFORTS else 0,
        key=f"wf_effort_{uid}",
        format_func=lambda e: t("wf_inherit") if e is None else e,
        disabled=locked,
    )
    step["max_tool_calls"] = int(
        c3.number_input(
            t("wf_max_tool_calls"), 1, 20, value=step.get("max_tool_calls", 6), key=f"wf_calls_{uid}", disabled=locked
        )
    )
    st.caption(t("wf_output_fields_help"))
    step["output_fields"] = _fields_editor(
        f"wf_out_{uid}",
        step.get("output_fields") or [],
        ["name", "type", "required", "description"],
        OUTPUT_TYPES,
        locked,
    )


def _tool_fields(step: dict, uid: str, catalog: dict[str, dict], locked: bool) -> None:
    names = sorted(catalog)
    current = step.get("tool_name")
    if current and current not in names:
        names.append(current)
    if not names:
        st.info(t("wf_no_tools"))
        return
    step["tool_name"] = st.selectbox(
        t("wf_tool"),
        names,
        index=names.index(current) if current in names else 0,
        key=f"wf_tool_{uid}",
        format_func=lambda n: (
            f"{n} · {t('wf_source_' + catalog[n]['source'])}" + ("" if catalog[n]["usable"] else " 🔒")
            if n in catalog
            else n
        ),
        disabled=locked,
    )
    tool = catalog.get(step["tool_name"])
    if tool is None:
        return
    st.caption(tool["description"][:300])
    properties = tool["input_schema"].get("properties") or {}
    required = set(tool["input_schema"].get("required") or [])
    args = dict(step.get("arguments") or {})
    out = {}
    for name, prop in properties.items():
        prop = prop if isinstance(prop, dict) else {}
        label = name + (" *" if name in required and not _optional(prop) else "")
        text = st.text_input(
            label,
            value=_argument_text(args.get(name)),
            key=f"wf_arg_{uid}_{name}",
            help=prop.get("description") or None,
            disabled=locked,
        )
        value = _argument_value(text, prop)
        if value is not None:
            out[name] = value
    step["arguments"] = out


def _optional(prop: dict) -> bool:
    kind = prop.get("type")
    return isinstance(kind, list) and "null" in kind


def _step(i: int, step: dict, steps: list[dict], wf: dict, catalog: dict, providers: list[str], manage: bool) -> None:
    uid, locked = step["_uid"], not manage
    icon = "🤖" if step["kind"] == "ai" else "🧰"
    title = f"{i + 1}. {icon} {step.get('name') or step.get('key') or t('wf_untitled')}"
    if step.get("condition"):
        title += f" · {t('wf_conditional')}"
    with st.expander(title, expanded=not step.get("key")):
        if manage:
            b0, b1, b2, _ = st.columns([1, 1, 1, 6])
            if b0.button("▲", key=f"wf_up_{uid}", disabled=i == 0, help=t("wf_move_up")):
                steps[i - 1], steps[i] = steps[i], steps[i - 1]
                st.rerun()
            if b1.button("▼", key=f"wf_down_{uid}", disabled=i == len(steps) - 1, help=t("wf_move_down")):
                steps[i + 1], steps[i] = steps[i], steps[i + 1]
                st.rerun()
            if b2.button("🗑", key=f"wf_remove_{uid}", help=t("wf_remove_step")):
                steps.pop(i)
                st.rerun()
        c0, c1 = st.columns(2)
        step["key"] = c0.text_input(
            t("wf_step_key"),
            value=step.get("key", ""),
            key=f"wf_key_{uid}",
            disabled=locked,
            help=t("wf_step_key_help"),
        ).strip()
        step["name"] = c1.text_input(
            t("wf_step_name"), value=step.get("name", ""), key=f"wf_sname_{uid}", disabled=locked
        )
        st.caption(_references(wf, steps[:i]))
        if step["kind"] == "ai":
            _ai_fields(step, uid, catalog, providers, locked)
        else:
            _tool_fields(step, uid, catalog, locked)
        cond = step.get("condition") or {}
        if st.checkbox(t("wf_run_only_if"), value=bool(cond), key=f"wf_cond_on_{uid}", disabled=locked):
            c2, c3, c4 = st.columns([3, 2, 2])
            value = c2.text_input(
                t("wf_cond_value"),
                value=cond.get("value", ""),
                key=f"wf_cond_v_{uid}",
                placeholder="{{steps.classify.output.category}}",
                disabled=locked,
            )
            op = c3.selectbox(
                t("wf_cond_op"),
                OPERATORS,
                index=OPERATORS.index(cond.get("op", "equals")),
                key=f"wf_cond_op_{uid}",
                format_func=lambda o: t(f"wf_op_{o}"),
                disabled=locked,
            )
            compare = c4.text_input(
                t("wf_cond_compare"),
                value=cond.get("compare", ""),
                key=f"wf_cond_c_{uid}",
                disabled=locked or op in ("is_empty", "is_not_empty"),
            )
            step["condition"] = {"value": value, "op": op, "compare": compare} if value.strip() else None
        else:
            step["condition"] = None
        errors = ["stop", "continue"]
        step["on_error"] = st.radio(
            t("wf_on_error"),
            errors,
            index=errors.index(step.get("on_error", "stop")),
            key=f"wf_err_{uid}",
            format_func=lambda e: t(f"wf_on_error_{e}"),
            horizontal=True,
            disabled=locked,
        )


def _steps(wf: dict, catalog: dict[str, dict], providers: list[str], manage: bool) -> None:
    st.caption(t("wf_steps_help"))
    steps = _draft(wf)
    for i, step in enumerate(steps):
        _step(i, step, steps, wf, catalog, providers, manage)
    if not manage:
        return
    c0, c1, c2 = st.columns([1, 1, 2])
    if c0.button(f"＋ {t('wf_add_ai_step')}", key=f"wf_add_ai_{wf['id']}", use_container_width=True):
        steps.append(
            {
                "_uid": uuid.uuid4().hex[:8],
                "kind": "ai",
                "key": f"step{len(steps) + 1}",
                "prompt": "",
                "on_error": "stop",
            }
        )
        st.rerun()
    if c1.button(f"＋ {t('wf_add_tool_step')}", key=f"wf_add_tool_{wf['id']}", use_container_width=True):
        steps.append({"_uid": uuid.uuid4().hex[:8], "kind": "tool", "key": f"step{len(steps) + 1}", "on_error": "stop"})
        st.rerun()
    if c2.button(t("wf_save_steps"), key=f"wf_save_steps_{wf['id']}", type="primary", use_container_width=True):
        clean = [{k: v for k, v in s.items() if k != "_uid"} for s in steps]
        if call(api.update_workflow, wf["id"], {"steps": clean}, success=t("wf_saved")):
            st.session_state.pop(f"wf_draft_{wf['id']}", None)
            st.rerun()


# ---------- run ----------


def _input_widget(field: dict, key: str):
    label = field["name"] + ("" if field.get("required", True) else f" ({t('wf_optional')})")
    help_text = field.get("description") or None
    kind = field.get("type", "string")
    if kind == "boolean":
        return st.checkbox(label, key=key, help=help_text)
    if kind in ("number", "integer"):
        text = st.text_input(label, key=key, help=help_text)
        if not text.strip():
            return None
        try:
            return int(text) if kind == "integer" else float(text)
        except ValueError:
            return text  # the API answers 422 with the reason
    if kind == "object":
        text = st.text_area(label, key=key, help=help_text, placeholder="{}")
        try:
            return json.loads(text) if text.strip() else None
        except ValueError:
            return text
    text = st.text_input(label, key=key, help=help_text)
    return text if text.strip() or field.get("required", True) else None


def _run_tab(wf: dict, manage: bool) -> None:
    current = f"wf_run_{wf['id']}"
    if manage:
        with st.form(f"wf_run_form_{wf['id']}"):
            values = {f["name"]: _input_widget(f, f"wf_in_{wf['id']}_{f['name']}") for f in wf["input_fields"]}
            if st.form_submit_button(f"▶ {t('wf_run')}", type="primary", disabled=not wf["steps"]):
                run = call(api.start_run, wf["id"], {k: v for k, v in values.items() if v is not None})
                if run:
                    st.session_state[current] = run["id"]
        if not wf["steps"]:
            st.caption(t("wf_no_steps"))
    else:
        st.info(t("wf_run_needs_manage"))
    run_id = st.session_state.get(current)
    if run_id:
        first = call(api.get_run, run_id)
        if first:
            active = first["status"] not in FINISHED
            st.fragment(run_every=2 if active else None)(_live_run)(run_id, manage)
    _history(wf)


def _live_run(run_id: str, manage: bool) -> None:
    run = call(api.get_run, run_id)
    if run is None:
        return
    _show_run(run, manage)
    if run["status"] in FINISHED and st.session_state.get(f"wf_live_{run_id}") != run["status"]:
        st.session_state[f"wf_live_{run_id}"] = run["status"]
        st.rerun()  # stop polling: the whole tab reruns without the timer


def _show_run(run: dict, manage: bool) -> None:
    icon = STATUS_ICONS.get(run["status"], "")
    st.markdown(
        f"**{icon} {t('wf_status_' + run['status'])}** · {fmt_time(run['created_at'])} · {run['billed_tokens']} {t('wf_tokens')}"
    )
    if manage and run["status"] not in FINISHED and not run["cancel_requested"]:
        if st.button(t("wf_cancel"), key=f"wf_cancel_{run['id']}"):
            call(api.cancel_run, run["id"], success=t("wf_cancel_requested"))
    for step in run["steps"]:
        duration = f" · {step['duration_ms'] / 1000:.1f} s" if step.get("duration_ms") is not None else ""
        tokens = f" · {step['billed_tokens']} {t('wf_tokens')}" if step.get("billed_tokens") else ""
        with st.expander(f"{STATUS_ICONS.get(step['status'], '')} {step['name']}{duration}{tokens}"):
            if step.get("error"):
                st.error(step["error"])
            if step.get("output") is not None:
                if isinstance(step["output"], dict | list):
                    st.json(step["output"], expanded=False)
                else:
                    st.write(step["output"])
            if step.get("tool_calls"):
                st.caption(
                    t("wf_tool_calls")
                    + ": "
                    + ", ".join(f"{c['tool']}{'' if c.get('ok') else ' ✗'}" for c in step["tool_calls"])
                )
            if step.get("missing"):
                st.caption(t("wf_missing_refs", refs=", ".join(step["missing"])))
    if run["status"] == "running":
        st.caption(t("wf_running"))
    if run.get("error"):
        st.error(run["error"])
    if run["status"] == "completed":
        st.markdown(f"**{t('wf_result')}**")
        if isinstance(run["output"], dict | list):
            st.json(run["output"])
        else:
            st.write(run["output"])


def _started_by(run: dict, members: dict[str, str]) -> str:
    if run.get("api_key_id"):
        return f"🔑 {run.get('api_key_name') or t('wf_deleted_key')}"
    return f"👤 {members.get(run.get('started_by_user_id') or '', t('wf_former_member'))}"


def _history(wf: dict) -> None:
    runs = call(api.list_runs, wf["id"]) or []
    if not runs:
        return
    members = {m["user_id"]: m["full_name"] for m in call(api.members) or []}
    st.markdown(f"**{t('wf_history')}**")
    st.dataframe(
        [
            {
                t("wf_col_time"): fmt_time(r["created_at"]),
                t("wf_col_by"): _started_by(r, members),
                t("wf_col_status"): f"{STATUS_ICONS.get(r['status'], '')} {t('wf_status_' + r['status'])}",
                t("wf_col_steps"): sum(1 for s in r["steps"] if s["status"] == "completed"),
                t("wf_tokens"): r["billed_tokens"],
            }
            for r in runs
        ],
        hide_index=True,
        use_container_width=True,
    )
    picked = st.selectbox(
        t("wf_open_run"),
        [None, *[r["id"] for r in runs]],
        format_func=lambda i: (
            "—" if i is None else next(f"{fmt_time(r['created_at'])} · {r['status']}" for r in runs if r["id"] == i)
        ),
        key=f"wf_pick_run_{wf['id']}",
    )
    if picked:
        st.session_state[f"wf_run_{wf['id']}"] = picked


# ---------- page ----------


def _detail(wf: dict, manage: bool) -> None:
    status = t("wf_status_active") if wf["is_active"] else t("wf_status_off")
    st.subheader(wf["name"])
    st.markdown(f"`{wf['slug']}` · {status} · {t('wf_step_count', count=len(wf['steps']))}")
    for w in wf["warnings"]:
        st.warning(w, icon="⚠️")
    setup, steps, run = st.tabs(
        [f"⚙️ {t('wf_tab_setup')}", f"🔀 {t('wf_tab_steps')} ({len(wf['steps'])})", f"▶ {t('wf_tab_run')}"]
    )
    with setup:
        _setup(wf, manage)
    with steps:
        catalog = {c["name"]: c for c in call(api.step_catalog) or []}
        providers = (call(api.ai_settings) or {}).get("providers", [])
        _steps(wf, catalog, providers, manage)
    with run:
        _run_tab(wf, manage)


def render() -> None:
    st.title(t("workflows"))
    st.caption(t("workflows_subtitle"))
    manage = can("workflows.manage")
    if not manage:
        st.info(t("wf_read_only"))
    flows = call(api.list_workflows) or []
    left, right = st.columns([1, 3])
    with left:
        _rail(flows, manage)
    with right:
        selected = st.session_state.get(_SELECTED)
        if selected == "new" and manage:
            _new()
            return
        if not any(w["id"] == selected for w in flows):
            st.info(t("wf_empty_state") if not flows else t("wf_select"))
            return
        wf = call(api.get_workflow, selected)  # with the warnings that apply to this member
        if wf:
            _detail(wf, manage)
