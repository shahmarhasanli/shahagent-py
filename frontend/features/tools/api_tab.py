"""API tools tab: a connection list on the left; the selected REST API on the right with Connection
(base URL, default headers, authentication, test, delete), Import (tools from an OpenAPI spec) and
Tools (define HTTP tools, publish, use cases, test). Backend: app/features/api_tools."""

import json

import pandas as pd
import streamlit as st

from core.i18n import t
from core.ui import call, can, fmt_time
from features.tools import api
from features.tools.common import USE_CASES, access, auth_fields, deleted, sample_arguments, status_dot, tool_rules

_SELECTED = "api_selected"  # session key: a connection id, "new", or None
_PREVIEW = "api_openapi_preview"  # session key: {"connection": id, "source": {...}, "preview": {...}}
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
LOCATIONS = ["path", "query", "header", "body"]
TYPES = ["string", "integer", "number", "boolean", "array", "object"]


# ---------- tables ----------


def _headers_editor(key: str, headers: dict[str, str]) -> dict[str, str]:
    """Default headers as an editable two-column table."""
    frame = pd.DataFrame([{"header": k, "value": v} for k, v in headers.items()], columns=["header", "value"])
    edited = st.data_editor(
        frame,
        key=key,
        num_rows="dynamic",
        use_container_width=True,
        column_config={
            "header": st.column_config.TextColumn(t("api_header_name")),
            "value": st.column_config.TextColumn(t("api_header_value")),
        },
    )
    out = {}
    for row in edited.fillna("").to_dict("records"):
        if str(row["header"]).strip():
            out[str(row["header"]).strip()] = str(row["value"])
    return out


def _parameters_editor(key: str, parameters: list[dict]) -> list[dict]:
    """A tool's parameters: name, where it goes, type, required, description."""
    columns = ["name", "location", "type", "required", "description"]
    frame = pd.DataFrame(
        [{c: p.get(c, False if c == "required" else "") for c in columns} for p in parameters], columns=columns
    )
    frame["required"] = frame["required"].astype(bool)
    edited = st.data_editor(
        frame,
        key=key,
        num_rows="dynamic",
        use_container_width=True,
        column_config={
            "name": st.column_config.TextColumn(t("api_param_name"), required=True),
            "location": st.column_config.SelectboxColumn(t("api_param_location"), options=LOCATIONS, default="query"),
            "type": st.column_config.SelectboxColumn(t("api_param_type"), options=TYPES, default="string"),
            "required": st.column_config.CheckboxColumn(t("api_param_required"), default=False),
            "description": st.column_config.TextColumn(t("api_param_description")),
        },
    )
    out = []
    for row in edited.fillna("").to_dict("records"):
        name = str(row["name"]).strip()
        if not name:
            continue
        location = row["location"] or "query"
        out.append(
            {
                "name": name,
                "location": location,
                "type": row["type"] or "string",
                "required": bool(row["required"]) or location == "path",
                "description": str(row["description"]),
            }
        )
    return out


# ---------- connections ----------


def _rail(connections: list[dict], manage: bool) -> None:
    st.markdown(f"**{t('api_rail_title')}**")
    query = st.text_input(
        t("api_search"), key="api_search", placeholder=t("api_search"), label_visibility="collapsed"
    ).strip()
    if manage and st.button(f"＋ {t('api_new_connection')}", use_container_width=True):
        st.session_state[_SELECTED] = "new"
        st.rerun()
    if not connections:
        st.caption(t("api_no_connections"))
        return
    shown = [c for c in connections if query.lower() in f"{c['name']} {c['base_url']}".lower()]
    if not shown:
        st.caption(t("no_match"))
    for c in shown:
        label = f"{status_dot(c)} {c['name']}  ·  {c['published_count']}/{c['tool_count']}"
        kind = "primary" if st.session_state.get(_SELECTED) == c["id"] else "secondary"
        if st.button(label, key=f"api_pick_{c['id']}", use_container_width=True, type=kind):
            st.session_state[_SELECTED] = c["id"]
            st.rerun()
    st.caption(t("api_counts_hint"))


def _connection_fields(connection: dict | None, key: str) -> dict:
    current = connection or {}
    name = st.text_input(t("field_display_name"), value=current.get("name", ""), placeholder="CRM")
    base_url = st.text_input(
        t("api_base_url"),
        value=current.get("base_url", ""),
        placeholder="https://api.example.com/v1",
        help=t("api_base_url_help"),
    )
    description = st.text_area(t("field_description"), value=current.get("description", ""), height=68)
    st.markdown(f"**{t('api_default_headers')}**")
    st.caption(t("api_default_headers_help"))
    headers = _headers_editor(f"{key}_headers", current.get("default_headers") or {})
    return {
        "name": name.strip(),
        "base_url": base_url.strip(),
        "description": description,
        "default_headers": headers,
        **auth_fields(connection),
    }


def _new_connection() -> None:
    st.subheader(t("api_create_title"))
    st.caption(t("api_create_hint"))
    with st.form("api_new_connection"):
        values = _connection_fields(None, "api_new")
        slug = st.text_input(t("slug"), max_chars=20, placeholder="crm", help=t("slug_help"))
        if st.form_submit_button(t("api_add_connection"), type="primary"):
            body = {k: v for k, v in values.items() if v is not None}
            if slug.strip():
                body["slug"] = slug.strip()
            created = call(api.create_api_connection, body, success=t("api_connection_added"))
            if created:
                st.session_state[_SELECTED] = created["id"]
                st.rerun()


def _connection_tab(connection: dict, manage: bool) -> None:
    st.markdown(
        f":gray-badge[{t('conn_auth_' + connection['auth_type'])}]"
        + (f" :green-badge[{t('conn_credential_saved')}]" if connection["has_credential"] else "")
        + f"  `{connection['slug']}_…`"
    )
    if connection["last_error"]:
        st.error(t("last_error", error=connection["last_error"]))
    elif connection["last_test_at"]:
        st.success(t("last_ok", when=fmt_time(connection["last_test_at"])))
    if not manage:
        st.write(connection["base_url"])
        return
    with st.form(f"api_test_{connection['id']}"):
        path = st.text_input(t("api_test_path"), placeholder="/health", help=t("api_test_path_help"))
        if st.form_submit_button(f"🔌 {t('api_test_connection')}"):
            result = call(api.test_api_connection, connection["id"], path.strip())
            if result and result["ok"]:
                st.success(t("api_test_passed", status=result["status"], ms=result["duration_ms"]))
            elif result:
                st.error(t("api_test_failed", error=result.get("error") or f"HTTP {result.get('status')}"))
                if result.get("status") in (401, 403):
                    st.warning(t("api_check_credentials"))
            if result and result.get("body"):
                st.code(result["body"], language=None)
    st.markdown(f"**{t('api_section_connection')}**")
    with st.form(f"api_setup_{connection['id']}"):
        values = _connection_fields(connection, f"api_setup_{connection['id']}")
        clear = st.checkbox(t("conn_clear_credential")) if connection["has_credential"] else False
        if st.form_submit_button(t("save"), type="primary"):
            changes = {k: v for k, v in values.items() if v is not None or k == "auth_header_name"}
            changes["clear_credential"] = clear
            if call(api.update_api_connection, connection["id"], changes, success=t("saved")):
                st.rerun()
    with st.expander(f"⚠️ {t('danger_zone')}"):
        st.caption(t("api_danger_help"))
        sure = st.checkbox(t("delete_confirm", name=connection["name"]), key=f"api_del_ok_{connection['id']}")
        if st.button(t("api_delete_connection"), disabled=not sure, key=f"api_del_{connection['id']}"):
            if call(deleted, api.delete_api_connection, connection["id"], success=t("api_connection_deleted")):
                st.session_state[_SELECTED] = None
                st.rerun()


# ---------- OpenAPI import ----------


def _spec_source(connection_id: str) -> dict | None:
    """Pasted text, an uploaded file or a URL; None until one is given."""
    kind = st.radio(
        t("api_spec_source"),
        ["paste", "file", "url"],
        horizontal=True,
        key=f"api_spec_kind_{connection_id}",
        format_func=lambda k: t(f"api_spec_{k}"),
    )
    if kind == "url":
        url = st.text_input(
            t("api_spec_url"), placeholder="https://api.example.com/openapi.json", key=f"api_spec_url_{connection_id}"
        )
        return {"url": url.strip()} if url.strip() else None
    if kind == "file":
        upload = st.file_uploader(
            t("api_spec_file"), type=["json", "yaml", "yml"], key=f"api_spec_file_{connection_id}"
        )
        return {"spec": upload.getvalue().decode("utf-8", errors="replace")} if upload else None
    text = st.text_area(t("api_spec_paste"), height=200, key=f"api_spec_text_{connection_id}")
    return {"spec": text} if text.strip() else None


def _import_tab(connection: dict) -> None:
    st.caption(t("api_import_hint"))
    source = _spec_source(connection["id"])
    if st.button(f"🔎 {t('api_spec_preview')}", disabled=source is None, key=f"api_spec_go_{connection['id']}"):
        preview = call(api.preview_openapi, connection["id"], source)
        if preview:
            st.session_state[_PREVIEW] = {"connection": connection["id"], "source": source, "preview": preview}
    saved = st.session_state.get(_PREVIEW)
    if not saved or saved["connection"] != connection["id"]:
        return
    preview = saved["preview"]
    title = " ".join(p for p in (preview["title"], preview["version"]) if p) or t("api_spec_untitled")
    st.markdown(f"**{title}** · {t('api_spec_operations', count=len(preview['operations']))}")
    base = connection["base_url"].rstrip("/")
    if preview["servers"] and base not in {s.rstrip("/") for s in preview["servers"]}:
        st.info(t("api_spec_servers", servers=", ".join(preview["servers"][:3]), base=base))
    importable = sum(1 for op in preview["operations"] if not op["problem"])
    # Ticking "Select all" rebuilds the table (a new key) with every importable operation ticked.
    all_key = f"api_spec_all_{connection['id']}"
    pick_all = st.checkbox(t("tools_select_all", count=importable), key=all_key)
    rows = pd.DataFrame(
        [
            {
                "import": pick_all and not op["problem"],
                "operation": f"{op['method']} {op['path']}",
                "name": op["name"],
                "summary": op["display_name"],
                "status": op["problem"] or (t("api_spec_exists") if op["exists"] else ""),
            }
            for op in preview["operations"]
        ]
    )
    with st.form(f"api_spec_import_{connection['id']}"):
        edited = st.data_editor(
            rows,
            key=f"api_spec_rows_{connection['id']}_{pick_all}",
            hide_index=True,
            use_container_width=True,
            disabled=["operation", "name", "summary", "status"],
            column_config={
                "import": st.column_config.CheckboxColumn(t("api_spec_pick")),
                "operation": st.column_config.TextColumn(t("api_spec_operation")),
                "name": st.column_config.TextColumn(t("api_spec_tool_name")),
                "summary": st.column_config.TextColumn(t("tool_display_name")),
                "status": st.column_config.TextColumn(t("api_spec_status")),
            },
        )
        st.caption(t("api_spec_problem_hint"))
        publish = st.toggle(t("api_publish_now"), value=False)
        use_cases = st.multiselect(
            t("use_cases_title"), USE_CASES, default=["staff"], format_func=lambda u: t(f"tool_for_{u}")
        )
        st.caption(t("use_cases_help"))
        if st.form_submit_button(t("api_spec_import"), type="primary"):
            picked = [i for i, row in enumerate(edited.to_dict("records")) if row["import"]]
            keys = [preview["operations"][i]["key"] for i in picked if not preview["operations"][i]["problem"]]
            if not keys:
                st.warning(t("api_spec_pick_some"))
            else:
                created = call(api.import_openapi, connection["id"], saved["source"], keys, publish, use_cases)
                if created:
                    st.session_state.pop(_PREVIEW, None)
                    st.success(t("api_spec_imported", count=len(created)))
                    st.rerun()


# ---------- tools ----------


def _new_tool(connection: dict) -> None:
    with st.expander(f"＋ {t('api_new_tool')}"):
        st.caption(t("api_new_tool_hint"))
        with st.form(f"api_new_tool_{connection['id']}"):
            display = st.text_input(t("tool_display_name"), placeholder="Get order")
            description = st.text_area(t("tool_description"), help=t("tool_description_help"))
            method_col, path_col = st.columns([1, 3])
            method = method_col.selectbox(t("api_method"), METHODS)
            path = path_col.text_input(t("api_path"), placeholder="/orders/{order_id}", help=t("api_path_help"))
            st.markdown(f"**{t('api_parameters')}**")
            st.caption(t("api_parameters_help"))
            parameters = _parameters_editor(f"api_new_params_{connection['id']}", [])
            use_cases = st.multiselect(
                t("use_cases_title"), USE_CASES, default=["staff"], format_func=lambda u: t(f"tool_for_{u}")
            )
            publish = st.toggle(t("api_publish_now"), value=False)
            if st.form_submit_button(t("api_add_tool"), type="primary"):
                body = {
                    "connection_id": connection["id"],
                    "display_name": display.strip(),
                    "description": description,
                    "method": method,
                    "path": path.strip(),
                    "parameters": parameters,
                    "use_cases": use_cases,
                    "published": publish,
                }
                if call(api.create_api_tool, body, success=t("api_tool_added")):
                    st.rerun()


def _test_panel(tool: dict) -> None:
    st.markdown(f"**{t('tool_test')}**")
    st.caption(t("api_test_tool_help"))
    with st.form(f"api_tool_test_{tool['id']}"):
        raw = st.text_area(
            t("tool_test_arguments"),
            value=json.dumps(sample_arguments(tool["input_schema"]), indent=2, ensure_ascii=False),
            height=120,
        )
        if not st.form_submit_button(f"▶ {t('tool_run_test')}"):
            return
        try:
            arguments = json.loads(raw or "{}")
        except ValueError:
            st.error(t("tool_bad_json"))
            return
        if not isinstance(arguments, dict):
            st.error(t("tool_bad_json"))
            return
        result = call(api.test_api_tool, tool["id"], arguments)
        if not result:
            return
        if result.get("request"):
            st.caption(t("api_request_sent", request=result["request"]))
        if result["ok"]:
            st.success(t("tool_test_ok", ms=result["duration_ms"]))
        else:
            st.error(t("tool_test_failed", error=result.get("error") or f"HTTP {result.get('status')}"))
            if result.get("status") in (401, 403):
                st.warning(t("api_check_credentials"))
        if result.get("result"):
            st.code(result["result"], language=None)


def _tool_editor(tool: dict, manage: bool, rules: dict[str, dict], subjects: dict | None) -> None:
    state = t("tool_published") if tool["published"] else t("tool_draft")
    badges = f" · :{'green' if tool['published'] else 'gray'}-badge[{state}]"
    if not tool["read_only"]:
        badges += f" · :orange-badge[{t('write_tool')}]"
    rule = rules.get(tool["name"])
    if rule and rule["restricted"]:
        badges += f" · :orange-badge[🔒 {t('restricted_tool')}]"
    with st.expander(f"`{tool['name']}` · {tool['method']} {tool['path']}{badges}"):
        where = ", ".join(t(f"tool_for_{u}") for u in tool["use_cases"]) or t("tool_no_use_cases")
        st.caption(f"{tool['display_name']} · {where}")
        if not tool["strict"]:
            st.caption(t("tool_not_strict"))
        if not manage:
            st.write(tool["description"])
            with st.popover(t("tool_input_schema")):
                st.json(tool["input_schema"])
            return
        with st.form(f"api_tool_{tool['id']}"):
            display = st.text_input(t("tool_display_name"), value=tool["display_name"])
            description = st.text_area(
                t("tool_description"), value=tool["description"], help=t("tool_description_help")
            )
            method_col, path_col = st.columns([1, 3])
            method = method_col.selectbox(t("api_method"), METHODS, index=METHODS.index(tool["method"]))
            path = path_col.text_input(t("api_path"), value=tool["path"], help=t("api_path_help"))
            st.markdown(f"**{t('api_parameters')}**")
            parameters = _parameters_editor(f"api_params_{tool['id']}", tool["parameters"])
            published = st.toggle(t("tool_published"), value=tool["published"])
            use_cases = st.multiselect(
                t("use_cases_title"), USE_CASES, default=tool["use_cases"], format_func=lambda u: t(f"tool_for_{u}")
            )
            st.caption(t("use_cases_help"))
            if method != "GET" and "customer" in use_cases:
                st.warning(t("tool_write_to_customers"))
            timeout_col, limit_col = st.columns(2)
            timeout = timeout_col.number_input(t("api_timeout"), 1, 60, value=tool["timeout_s"])
            limit = limit_col.number_input(
                t("tool_max_result_chars"), 500, 50_000, value=tool["max_result_chars"], step=500
            )
            if st.form_submit_button(t("save"), type="primary"):
                changes = {
                    "display_name": display.strip() or tool["display_name"],
                    "description": description,
                    "method": method,
                    "path": path.strip(),
                    "parameters": parameters,
                    "published": published,
                    "use_cases": use_cases,
                    "timeout_s": int(timeout),
                    "max_result_chars": int(limit),
                }
                if call(api.update_api_tool, tool["id"], changes, success=t("saved")):
                    st.rerun()
        _test_panel(tool)
        if rule and "staff" in tool["use_cases"] and tool["published"]:
            access(rule, subjects)
        if st.button(t("tool_delete"), key=f"api_tool_del_{tool['id']}"):
            if call(deleted, api.delete_api_tool, tool["id"], success=t("tool_deleted")):
                st.rerun()
        with st.popover(t("tool_input_schema")):
            st.json(tool["input_schema"])


def _tools_tab(connection: dict, manage: bool) -> None:
    if manage:
        _new_tool(connection)
    if not connection["tools"]:
        st.caption(t("api_no_tools"))
        return
    rules, subjects = tool_rules() if manage else ({}, None)
    for tool in connection["tools"]:
        _tool_editor(tool, manage, rules, subjects)


def render() -> None:
    st.caption(t("tab_api_hint"))
    manage = can("tools.manage")
    if not manage:
        st.info(t("tools_read_only"))
    connections = call(api.list_api_connections)
    if connections is None:
        return
    selected = st.session_state.get(_SELECTED)
    if selected not in {"new", *(c["id"] for c in connections)}:
        selected = st.session_state[_SELECTED] = None
    rail, detail = st.columns([1, 3], gap="large")
    with rail:
        _rail(connections, manage)
    with detail:
        if selected == "new" and manage:
            _new_connection()
            return
        if selected is None:
            st.info(t("api_select_connection") if connections else t("api_empty_state"))
            return
        connection = call(api.get_api_connection, selected)
        if connection is None:
            return
        st.subheader(f"{status_dot(connection)} {connection['name']}")
        if connection["description"]:
            st.caption(connection["description"])
        labels = [t("api_tab_connection"), t("tab_tools", count=len(connection["tools"]))]
        if not manage:
            setup, tools = st.tabs(labels)
        else:
            setup, importer, tools = st.tabs([labels[0], t("api_tab_import"), labels[1]])
            with importer:
                _import_tab(connection)
        with setup:
            _connection_tab(connection, manage)
        with tools:
            _tools_tab(connection, manage)
