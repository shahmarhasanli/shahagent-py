"""Tools: what the AI can call, in tabs (same layout as Shahagent-ui's Tools page).

- Built-in: the tools in app/features/ai/tools.py, where they are used, and who on the team may use
  them in drafts (ai.manage).
- MCP servers: a server list on the left; the selected server on the right with Setup (endpoint,
  authentication, connection test, delete) and Tools (discover, import, publish, use cases, test).
- API tools: added in the next step.
"""

import json

import streamlit as st

from core.i18n import t
from core.ui import access_form, call, can, fmt_time
from features.tools import api

USE_CASES = ["customer", "staff"]
AUTH_TYPES = ["none", "bearer", "api_key", "basic"]
_SELECTED = "mcp_selected"  # session key: a server id, "new", or None


def _access(tool: dict, subjects: dict | None) -> None:
    """Who on the team may use a staff tool in suggested replies (ai.manage)."""
    if subjects is None:
        return
    saved = access_form(
        f"tool_access_{tool['name']}",
        subjects,
        restricted=tool["restricted"],
        role_ids=tool["role_ids"],
        user_ids=tool["user_ids"],
        title=t("tool_access"),
        toggle_label=t("restrict_tool"),
        toggle_help=t("restrict_tool_help"),
    )
    if saved and call(api.set_tool_access, tool["name"], *saved, success=t("saved")):
        st.rerun()


# ---------- built-in ----------


def _builtin() -> None:
    st.caption(t("builtin_help"))
    if not can("ai.manage"):
        st.info(t("builtin_needs_ai_manage"))
        return
    tools = [tool for tool in call(api.list_tools) or [] if tool.get("source", "builtin") == "builtin"]
    subjects = call(api.access_subjects)
    for tool in tools:
        where = " · ".join(t(f"tool_for_{a}") for a in tool["audiences"])
        badges = ""
        if not tool.get("read_only", True):
            badges += f" · :orange-badge[{t('write_tool')}]"
        if tool["restricted"]:
            badges += f" · :orange-badge[🔒 {t('restricted_tool')}]"
        with st.expander(f"`{tool['name']}` · {where}{badges}"):
            st.caption(tool["description"])
            if tool["permissions"]:
                st.caption(
                    t("tool_needs")
                    + ": "
                    + ", ".join(t("permission_" + p.replace(".", "_")) for p in tool["permissions"])
                )
            if "staff" not in tool["audiences"]:
                st.caption(t("tool_customer_only"))
                continue
            _access(tool, subjects)


# ---------- MCP servers ----------


def _deleted(delete, item_id: str) -> bool:
    """Delete endpoints answer 204 (None), and `call` returns None on errors too: True on success."""
    delete(item_id)
    return True


def _status(server: dict) -> str:
    if server["last_error"]:
        return "🔴"
    return "🟢" if server["last_test_at"] else "⚪"


def _server_rail(servers: list[dict], manage: bool) -> None:
    st.markdown(f"**{t('mcp_rail_title')}**")
    query = st.text_input(
        t("mcp_search"), key="mcp_search", placeholder=t("mcp_search"), label_visibility="collapsed"
    ).strip()
    if manage and st.button(f"＋ {t('mcp_new_server')}", use_container_width=True):
        st.session_state[_SELECTED] = "new"
        st.rerun()
    if not servers:
        st.caption(t("mcp_no_servers"))
        return
    shown = [s for s in servers if query.lower() in f"{s['name']} {s['url']}".lower()]
    if not shown:
        st.caption(t("mcp_no_match"))
    for s in shown:
        label = f"{_status(s)} {s['name']}  ·  {s['published_count']}/{s['tool_count']}"
        kind = "primary" if st.session_state.get(_SELECTED) == s["id"] else "secondary"
        if st.button(label, key=f"mcp_pick_{s['id']}", use_container_width=True, type=kind):
            st.session_state[_SELECTED] = s["id"]
            st.rerun()
    st.caption(t("mcp_counts_hint"))


def _server_fields(server: dict | None) -> dict:
    """Inputs for a new server or the Setup tab. Returns the values (credential None when blank)."""
    current = server or {}
    name = st.text_input(t("mcp_display_name"), value=current.get("name", ""), placeholder="Production MCP")
    url = st.text_input(
        t("mcp_endpoint_url"),
        value=current.get("url", ""),
        placeholder="https://mcp.example.com/mcp",
        help=t("mcp_endpoint_help"),
    )
    description = st.text_area(t("mcp_description"), value=current.get("description", ""), height=68)
    auth = st.selectbox(
        t("mcp_auth_type"),
        AUTH_TYPES,
        index=AUTH_TYPES.index(current.get("auth_type", "none")),
        format_func=lambda a: t(f"mcp_auth_{a}"),
    )
    header = st.text_input(
        t("mcp_auth_header"),
        value=current.get("auth_header_name") or "",
        placeholder="X-API-Key",
        help=t("mcp_auth_header_help"),
    )
    keep = server is not None and server["has_credential"]
    credential = st.text_input(
        t("mcp_credential"),
        type="password",
        placeholder=t("mcp_credential_keep") if keep else t("mcp_credential_placeholder"),
        help=t("mcp_credential_help"),
    )
    return {
        "name": name.strip(),
        "url": url.strip(),
        "description": description,
        "auth_type": auth,
        "auth_header_name": header.strip() or None,
        "credential": credential or None,
    }


def _new_server() -> None:
    st.subheader(t("mcp_create_title"))
    st.caption(t("mcp_create_hint"))
    with st.form("mcp_new_server"):
        values = _server_fields(None)
        slug = st.text_input(t("mcp_slug"), max_chars=20, placeholder="crm", help=t("mcp_slug_help"))
        if st.form_submit_button(t("mcp_add_server"), type="primary"):
            body = {k: v for k, v in values.items() if v is not None}
            if slug.strip():
                body["slug"] = slug.strip()
            created = call(api.create_mcp_server, body, success=t("mcp_server_added"))
            if created:
                st.session_state[_SELECTED] = created["id"]
                st.rerun()


def _setup_tab(server: dict, manage: bool) -> None:
    st.markdown(
        f":violet-badge[{t('mcp_transport_badge')}] :gray-badge[{t('mcp_auth_' + server['auth_type'])}]"
        + (f" :green-badge[{t('mcp_credential_saved')}]" if server["has_credential"] else "")
        + f"  `{server['slug']}_…`"
    )
    if server["last_error"]:
        st.error(t("mcp_last_error", error=server["last_error"]))
    elif server["last_test_at"]:
        st.success(t("mcp_last_ok", when=fmt_time(server["last_test_at"])))
    if not manage:
        st.write(server["url"])
        return
    if st.button(f"🔌 {t('mcp_test_connection')}", key="mcp_test"):
        result = call(api.test_mcp_server, server["id"])
        if result and result["ok"]:
            st.success(
                t(
                    "mcp_test_passed",
                    server=result.get("server_name") or "?",
                    version=result.get("server_version") or "?",
                    count=result.get("tool_count") or 0,
                )
            )
        elif result:
            st.error(t("mcp_test_failed", error=result.get("error") or ""))
    st.markdown(f"**{t('mcp_section_connection')}**")
    with st.form(f"mcp_setup_{server['id']}"):
        values = _server_fields(server)
        clear = st.checkbox(t("mcp_clear_credential")) if server["has_credential"] else False
        if st.form_submit_button(t("save"), type="primary"):
            changes = {k: v for k, v in values.items() if v is not None or k == "auth_header_name"}
            changes["clear_credential"] = clear
            if call(api.update_mcp_server, server["id"], changes, success=t("saved")):
                st.rerun()
    with st.expander(f"⚠️ {t('mcp_danger_zone')}"):
        st.caption(t("mcp_danger_help"))
        sure = st.checkbox(t("mcp_delete_confirm", name=server["name"]), key=f"mcp_del_ok_{server['id']}")
        if st.button(t("mcp_delete_server"), disabled=not sure, key=f"mcp_del_{server['id']}"):
            if call(_deleted, api.delete_mcp_server, server["id"], success=t("mcp_server_deleted")):
                st.session_state[_SELECTED] = None
                st.rerun()


def _sample_arguments(schema: dict) -> dict:
    """A starting point for the test panel: each property with an empty value of its type."""
    blank = {"string": "", "integer": 0, "number": 0, "boolean": False, "array": [], "object": {}}
    out = {}
    for key, spec in (schema.get("properties") or {}).items():
        kind = spec.get("type", "string") if isinstance(spec, dict) else "string"
        out[key] = blank.get(kind[0] if isinstance(kind, list) else kind, None)
    return out


def _discovered(server: dict, manage: bool) -> None:
    found = [d for d in server["discovered"] if not d["imported"]]
    if manage and st.button(f"🔎 {t('mcp_discover')}", key="mcp_discover"):
        if call(api.discover_mcp_tools, server["id"], success=t("mcp_discovered", count=len(server["discovered"]))):
            st.rerun()
    if server["discovered_at"]:
        st.caption(t("mcp_discovered_at", when=fmt_time(server["discovered_at"]), count=len(server["discovered"])))
    else:
        st.caption(t("mcp_not_discovered"))
    if not found or not manage:
        return
    st.markdown(f"**{t('mcp_available_tools')}**")
    with st.form(f"mcp_import_{server['id']}"):
        chosen = []
        for d in found:
            label = f"`{d['name']}`" + ("" if d["read_only"] else f" · :orange-badge[{t('write_tool')}]")
            if st.checkbox(label, key=f"mcp_pick_tool_{server['id']}_{d['name']}", help=d["description"] or None):
                chosen.append(d["name"])
        publish = st.toggle(t("mcp_import_publish"), value=False)
        use_cases = st.multiselect(
            t("use_cases_title"), USE_CASES, default=["staff"], format_func=lambda u: t(f"tool_for_{u}")
        )
        st.caption(t("use_cases_help"))
        if st.form_submit_button(t("mcp_import_selected"), type="primary"):
            if not chosen:
                st.warning(t("mcp_pick_some"))
            elif call(api.import_mcp_tools, server["id"], chosen, publish, use_cases, success=t("mcp_imported")):
                st.rerun()


def _tool_editor(tool: dict, manage: bool, rules: dict[str, dict], subjects: dict | None) -> None:
    state = t("mcp_published") if tool["published"] else t("mcp_draft")
    badges = f" · :{'green' if tool['published'] else 'gray'}-badge[{state}]"
    if not tool["read_only"]:
        badges += f" · :orange-badge[{t('write_tool')}]"
    rule = rules.get(tool["name"])
    if rule and rule["restricted"]:
        badges += f" · :orange-badge[🔒 {t('restricted_tool')}]"
    with st.expander(f"`{tool['name']}` · {tool['display_name']}{badges}"):
        where = ", ".join(t(f"tool_for_{u}") for u in tool["use_cases"]) or t("mcp_no_use_cases")
        st.caption(t("mcp_remote_name", name=tool["remote_name"]) + " · " + where)
        if not tool["strict"]:
            st.caption(t("mcp_not_strict"))
        if manage:
            with st.form(f"mcp_tool_{tool['id']}"):
                display = st.text_input(t("mcp_tool_display_name"), value=tool["display_name"])
                description = st.text_area(
                    t("mcp_tool_description"), value=tool["description"], help=t("mcp_tool_description_help")
                )
                published = st.toggle(t("mcp_published"), value=tool["published"])
                use_cases = st.multiselect(
                    t("use_cases_title"),
                    USE_CASES,
                    default=tool["use_cases"],
                    format_func=lambda u: t(f"tool_for_{u}"),
                )
                st.caption(t("use_cases_help"))
                if not tool["read_only"] and "customer" in use_cases:
                    st.warning(t("mcp_write_to_customers"))
                limit = st.number_input(
                    t("mcp_max_result_chars"), 500, 50_000, value=tool["max_result_chars"], step=500
                )
                if st.form_submit_button(t("save"), type="primary"):
                    changes = {
                        "display_name": display.strip() or tool["display_name"],
                        "description": description,
                        "published": published,
                        "use_cases": use_cases,
                        "max_result_chars": int(limit),
                    }
                    if call(api.update_mcp_tool, tool["id"], changes, success=t("saved")):
                        st.rerun()
            st.markdown(f"**{t('mcp_test_tool')}**")
            st.caption(t("mcp_test_tool_help"))
            with st.form(f"mcp_tool_test_{tool['id']}"):
                raw = st.text_area(
                    t("mcp_test_arguments"),
                    value=json.dumps(_sample_arguments(tool["input_schema"]), indent=2, ensure_ascii=False),
                    height=120,
                )
                if st.form_submit_button(f"▶ {t('mcp_run_test')}"):
                    try:
                        arguments = json.loads(raw or "{}")
                    except ValueError:
                        st.error(t("mcp_bad_json"))
                        arguments = None
                    if isinstance(arguments, dict):
                        result = call(api.test_mcp_tool, tool["id"], arguments)
                        if result and result["ok"]:
                            st.success(t("mcp_test_tool_ok", ms=result["duration_ms"]))
                            st.code(result["result"] or "", language=None)
                        elif result:
                            st.error(t("mcp_test_tool_failed", error=result.get("error") or ""))
            if rule and "staff" in tool["use_cases"] and tool["published"]:
                _access(rule, subjects)
            if st.button(t("mcp_delete_tool"), key=f"mcp_tool_del_{tool['id']}"):
                if call(_deleted, api.delete_mcp_tool, tool["id"], success=t("mcp_tool_deleted")):
                    st.rerun()
        else:
            st.write(tool["description"])
        with st.popover(t("mcp_input_schema")):
            st.json(tool["input_schema"])


def _tools_tab(server: dict, manage: bool) -> None:
    _discovered(server, manage)
    st.divider()
    st.markdown(f"**{t('mcp_imported_tools')}**")
    if not server["tools"]:
        st.caption(t("mcp_no_imported"))
        return
    rules, subjects = {}, None
    if manage and can("ai.manage"):
        rules = {r["name"]: r for r in call(api.list_tools) or [] if r.get("source") == "mcp"}
        subjects = call(api.access_subjects)
    for tool in server["tools"]:
        _tool_editor(tool, manage, rules, subjects)


def _mcp() -> None:
    st.caption(t("tab_mcp_hint"))
    manage = can("tools.manage")
    if not manage:
        st.info(t("tools_read_only"))
    servers = call(api.list_mcp_servers)
    if servers is None:
        return
    selected = st.session_state.get(_SELECTED)
    if selected not in {"new", *(s["id"] for s in servers)}:
        selected = st.session_state[_SELECTED] = None
    rail, detail = st.columns([1, 3], gap="large")
    with rail:
        _server_rail(servers, manage)
    with detail:
        if selected == "new" and manage:
            _new_server()
            return
        if selected is None:
            st.info(t("mcp_select_server") if servers else t("mcp_empty_state"))
            return
        server = call(api.get_mcp_server, selected)
        if server is None:
            return
        st.subheader(f"{_status(server)} {server['name']}")
        if server["description"]:
            st.caption(server["description"])
        setup, tools = st.tabs([t("mcp_tab_setup"), t("mcp_tab_tools", count=len(server["tools"]))])
        with setup:
            _setup_tab(server, manage)
        with tools:
            _tools_tab(server, manage)


def render() -> None:
    st.title(t("tools"))
    st.caption(t("tools_subtitle"))
    builtin, mcp, apis = st.tabs([f"🧩 {t('tab_builtin')}", f"🔌 {t('tab_mcp')}", f"🌐 {t('tab_api')}"])
    with builtin:
        _builtin()
    with mcp:
        _mcp()
    with apis:
        st.caption(t("tab_api_hint"))
        st.info(t("tab_not_ready"))
