"""Tools: what the AI can call, in tabs (same layout as Shahagent-ui's Tools page).

- Built-in: the tools in app/features/ai/tools.py, where they are used, and who on the team may use
  them in drafts (ai.manage).
- MCP servers and API tools: the workspace's own tools (added in the next steps).
"""

import streamlit as st

from core.i18n import t
from core.ui import access_form, call, can
from features.tools import api


def _builtin() -> None:
    st.caption(t("builtin_help"))
    if not can("ai.manage"):
        st.info(t("builtin_needs_ai_manage"))
        return
    tools = [tool for tool in call(api.list_tools) or [] if tool.get("source", "builtin") == "builtin"]
    subjects = call(api.access_subjects)
    for tool in tools:
        staff = "staff" in tool["audiences"]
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
            if not staff:
                st.caption(t("tool_customer_only"))
                continue
            if subjects is None:
                continue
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


def _not_yet(hint_key: str) -> None:
    st.caption(t(hint_key))
    st.info(t("tab_not_ready"))


def render() -> None:
    st.title(t("tools"))
    st.caption(t("tools_subtitle"))
    builtin, mcp, apis = st.tabs([f"🧩 {t('tab_builtin')}", f"🔌 {t('tab_mcp')}", f"🌐 {t('tab_api')}"])
    with builtin:
        _builtin()
    with mcp:
        _not_yet("tab_mcp_hint")
    with apis:
        _not_yet("tab_api_hint")
