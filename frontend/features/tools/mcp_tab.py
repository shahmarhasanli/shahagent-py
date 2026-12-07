"""MCP servers tab: a server list on the left; the selected server on the right with Setup
(endpoint, authentication, connection test, delete) and Tools (discover, import, publish, use cases,
test). Backend: app/features/mcp_connectors."""

import json

import streamlit as st

from core.i18n import t
from core.ui import call, can, fmt_time
from features.tools import api, mcp_catalog
from features.tools.common import (
    AUTH_TYPES,
    USE_CASES,
    access,
    auth_fields,
    deleted,
    sample_arguments,
    status_dot,
    tool_rules,
)

_SELECTED = "mcp_selected"  # session key: a server id, "catalog", "new", or None
_MCP_AUTH_TYPES = [*AUTH_TYPES, "oauth"]  # MCP servers can also sign in with OAuth


def _select(value: str | None) -> None:
    st.session_state[_SELECTED] = value
    st.rerun()


def _server_rail(servers: list[dict], manage: bool) -> None:
    st.markdown(f"**{t('mcp_rail_title')}**")
    query = st.text_input(
        t("mcp_search"), key="mcp_search", placeholder=t("mcp_search"), label_visibility="collapsed"
    ).strip()
    if manage:
        kind = "primary" if st.session_state.get(_SELECTED) == "catalog" else "secondary"
        if st.button(f"✨ {t('mcp_popular_servers')}", use_container_width=True, type=kind):
            _select("catalog")
        if st.button(f"＋ {t('mcp_new_server')}", use_container_width=True):
            _select("new")
    if not servers:
        st.caption(t("mcp_no_servers"))
        return
    shown = [s for s in servers if query.lower() in f"{s['name']} {s['url']}".lower()]
    if not shown:
        st.caption(t("no_match"))
    for s in shown:
        label = f"{status_dot(s)} {s['name']}  ·  {s['published_count']}/{s['tool_count']}"
        kind = "primary" if st.session_state.get(_SELECTED) == s["id"] else "secondary"
        if st.button(label, key=f"mcp_pick_{s['id']}", use_container_width=True, type=kind):
            st.session_state[_SELECTED] = s["id"]
            st.rerun()
    st.caption(t("mcp_counts_hint"))


def _server_fields(server: dict | None) -> dict:
    """Inputs for a new server or the Setup tab. Returns the values (credential None when blank)."""
    current = server or {}
    name = st.text_input(t("field_display_name"), value=current.get("name", ""), placeholder="Production MCP")
    url = st.text_input(
        t("mcp_endpoint_url"),
        value=current.get("url", ""),
        placeholder="https://mcp.example.com/mcp",
        help=t("mcp_endpoint_help"),
    )
    description = st.text_area(t("field_description"), value=current.get("description", ""), height=68)
    return {
        "name": name.strip(),
        "url": url.strip(),
        "description": description,
        **auth_fields(server, _MCP_AUTH_TYPES),
    }


def _new_server() -> None:
    st.subheader(t("mcp_create_title"))
    st.caption(t("mcp_create_hint"))
    with st.form("mcp_new_server"):
        values = _server_fields(None)
        slug = st.text_input(t("slug"), max_chars=20, placeholder="crm", help=t("slug_help"))
        if st.form_submit_button(t("mcp_add_server"), type="primary"):
            body = {k: v for k, v in values.items() if v is not None}
            if slug.strip():
                body["slug"] = slug.strip()
            created = call(api.create_mcp_server, body, success=t("mcp_server_added"))
            if created:
                st.session_state[_SELECTED] = created["id"]
                st.rerun()


def _oauth_status(server: dict, manage: bool) -> None:
    """An OAuth server: signed in or not, and a button to sign in (again) in the browser."""
    with st.container(border=True):
        if server["oauth_connected"]:
            st.markdown(f":green-badge[✓ {t('mcp_oauth_signed_in')}]")
        else:
            st.markdown(f":orange-badge[{t('mcp_oauth_not_signed_in')}]")
        st.caption(t("mcp_oauth_help"))
        if not manage:
            return
        key = f"mcp_oauth_{server['id']}"
        with st.form(key, border=False):
            client = mcp_catalog.client_fields(key, server["name"])
            label = t("mcp_oauth_sign_in_again") if server["oauth_connected"] else t("mcp_oauth_sign_in")
            if st.form_submit_button(f"🔑 {label}"):
                body = client if client.get("client_id") else None
                result = call(api.start_mcp_oauth, server["id"], body)
                mcp_catalog.handle_sign_in(result, server["name"], key, _select)


def _setup_tab(server: dict, manage: bool) -> None:
    st.markdown(
        f":violet-badge[{t('mcp_transport_badge')}] :gray-badge[{t('conn_auth_' + server['auth_type'])}]"
        + (f" :green-badge[{t('conn_credential_saved')}]" if server["has_credential"] else "")
        + f"  `{server['slug']}_…`"
    )
    if server["last_error"]:
        st.error(t("last_error", error=server["last_error"]))
    elif server["last_test_at"]:
        st.success(t("last_ok", when=fmt_time(server["last_test_at"])))
    if server["auth_type"] == "oauth":
        _oauth_status(server, manage)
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
        clear = st.checkbox(t("conn_clear_credential")) if server["has_credential"] else False
        if st.form_submit_button(t("save"), type="primary"):
            changes = {k: v for k, v in values.items() if v is not None or k == "auth_header_name"}
            changes["clear_credential"] = clear
            if call(api.update_mcp_server, server["id"], changes, success=t("saved")):
                st.rerun()
    with st.expander(f"⚠️ {t('danger_zone')}"):
        st.caption(t("mcp_danger_help"))
        sure = st.checkbox(t("delete_confirm", name=server["name"]), key=f"mcp_del_ok_{server['id']}")
        if st.button(t("mcp_delete_server"), disabled=not sure, key=f"mcp_del_{server['id']}"):
            if call(deleted, api.delete_mcp_server, server["id"], success=t("mcp_server_deleted")):
                st.session_state[_SELECTED] = None
                st.rerun()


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
    keys = {d["name"]: f"mcp_pick_tool_{server['id']}_{d['name']}" for d in found}
    all_key = f"mcp_pick_all_{server['id']}"

    def pick_all() -> None:  # runs before the rerun, so the tool checkboxes take the new value
        for key in keys.values():
            st.session_state[key] = st.session_state[all_key]

    st.checkbox(t("tools_select_all", count=len(found)), key=all_key, on_change=pick_all)
    with st.form(f"mcp_import_{server['id']}"):
        chosen = []
        for d in found:
            label = f"`{d['name']}`" + ("" if d["read_only"] else f" · :orange-badge[{t('write_tool')}]")
            if st.checkbox(label, key=keys[d["name"]], help=d["description"] or None):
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
    state = t("tool_published") if tool["published"] else t("tool_draft")
    badges = f" · :{'green' if tool['published'] else 'gray'}-badge[{state}]"
    if not tool["read_only"]:
        badges += f" · :orange-badge[{t('write_tool')}]"
    rule = rules.get(tool["name"])
    if rule and rule["restricted"]:
        badges += f" · :orange-badge[🔒 {t('restricted_tool')}]"
    with st.expander(f"`{tool['name']}` · {tool['display_name']}{badges}"):
        where = ", ".join(t(f"tool_for_{u}") for u in tool["use_cases"]) or t("tool_no_use_cases")
        st.caption(t("mcp_remote_name", name=tool["remote_name"]) + " · " + where)
        if not tool["strict"]:
            st.caption(t("tool_not_strict"))
        if manage:
            with st.form(f"mcp_tool_{tool['id']}"):
                display = st.text_input(t("tool_display_name"), value=tool["display_name"])
                description = st.text_area(
                    t("tool_description"), value=tool["description"], help=t("tool_description_help")
                )
                published = st.toggle(t("tool_published"), value=tool["published"])
                use_cases = st.multiselect(
                    t("use_cases_title"),
                    USE_CASES,
                    default=tool["use_cases"],
                    format_func=lambda u: t(f"tool_for_{u}"),
                )
                st.caption(t("use_cases_help"))
                if not tool["read_only"] and "customer" in use_cases:
                    st.warning(t("tool_write_to_customers"))
                limit = st.number_input(
                    t("tool_max_result_chars"), 500, 50_000, value=tool["max_result_chars"], step=500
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
            st.markdown(f"**{t('tool_test')}**")
            st.caption(t("mcp_test_tool_help"))
            with st.form(f"mcp_tool_test_{tool['id']}"):
                raw = st.text_area(
                    t("tool_test_arguments"),
                    value=json.dumps(sample_arguments(tool["input_schema"]), indent=2, ensure_ascii=False),
                    height=120,
                )
                if st.form_submit_button(f"▶ {t('tool_run_test')}"):
                    try:
                        arguments = json.loads(raw or "{}")
                    except ValueError:
                        st.error(t("tool_bad_json"))
                        arguments = None
                    if isinstance(arguments, dict):
                        result = call(api.test_mcp_tool, tool["id"], arguments)
                        if result and result["ok"]:
                            st.success(t("tool_test_ok", ms=result["duration_ms"]))
                            st.code(result["result"] or "", language=None)
                        elif result:
                            st.error(t("tool_test_failed", error=result.get("error") or ""))
            if rule and "staff" in tool["use_cases"] and tool["published"]:
                access(rule, subjects)
            if st.button(t("tool_delete"), key=f"mcp_tool_del_{tool['id']}"):
                if call(deleted, api.delete_mcp_tool, tool["id"], success=t("tool_deleted")):
                    st.rerun()
        else:
            st.write(tool["description"])
        with st.popover(t("tool_input_schema")):
            st.json(tool["input_schema"])


def _tools_tab(server: dict, manage: bool) -> None:
    _discovered(server, manage)
    st.divider()
    st.markdown(f"**{t('mcp_imported_tools')}**")
    if not server["tools"]:
        st.caption(t("mcp_no_imported"))
        return
    rules, subjects = tool_rules() if manage else ({}, None)
    for tool in server["tools"]:
        _tool_editor(tool, manage, rules, subjects)


def render() -> None:
    st.caption(t("tab_mcp_hint"))
    manage = can("tools.manage")
    if not manage:
        st.info(t("tools_read_only"))
    servers = call(api.list_mcp_servers)
    if servers is None:
        return
    selected = st.session_state.get(_SELECTED)
    if selected not in {"new", "catalog", *(s["id"] for s in servers)}:
        selected = st.session_state[_SELECTED] = None
    if selected is None and not servers:
        selected = "catalog"  # a workspace with no servers starts on the popular ones
    rail, detail = st.columns([1, 3], gap="large")
    with rail:
        _server_rail(servers, manage)
    with detail:
        if selected == "new" and manage:
            _new_server()
            return
        if selected == "catalog":
            mcp_catalog.render(manage, open_server=_select, new_server=lambda: _select("new"))
            return
        if selected is None:
            st.info(t("mcp_select_server") if servers else t("mcp_empty_state"))
            return
        server = call(api.get_mcp_server, selected)
        if server is None:
            return
        mcp_catalog.sign_in_panel(_select)
        st.subheader(f"{status_dot(server)} {server['name']}")
        if server["description"]:
            st.caption(server["description"])
        setup, tools = st.tabs([t("mcp_tab_setup"), t("tab_tools", count=len(server["tools"]))])
        with setup:
            _setup_tab(server, manage)
        with tools:
            _tools_tab(server, manage)
