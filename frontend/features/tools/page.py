"""Tools: what the AI can call, in tabs (same layout as Shahagent-ui's Tools page).

- Built-in: the tools in app/features/ai/tools.py, where they are used, and who on the team may use
  them in drafts (ai.manage).
- MCP servers (mcp_tab.py) and API tools (api_tab.py): the workspace's own tools.
"""

import streamlit as st

from core.i18n import t
from core.ui import call, can
from features.tools import api, api_tab, mcp_tab
from features.tools.common import access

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
            access(tool, subjects)


def render() -> None:
    st.title(t("tools"))
    st.caption(t("tools_subtitle"))
    builtin, mcp, apis = st.tabs([f"🧩 {t('tab_builtin')}", f"🔌 {t('tab_mcp')}", f"🌐 {t('tab_api')}"])
    with builtin:
        _builtin()
    with mcp:
        mcp_tab.render()
    with apis:
        api_tab.render()
