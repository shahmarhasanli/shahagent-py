import streamlit as st

from core.i18n import t
from core.ui import access_form, call, can, fmt_time
from features.ai import api

EFFORTS = [None, "low", "medium", "high", "xhigh", "max"]
PROVIDER_NAMES = {
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI",
    "deepseek": "DeepSeek",
    "gemini": "Google Gemini",
}


def _usage() -> None:
    usage = call(api.get_usage)
    if not usage:
        return
    limit = usage["token_limit"]
    c1, c2, c3 = st.columns(3)
    c1.metric(t("tokens_used"), f"{usage['tokens_used']:,}")
    c2.metric(t("token_limit"), f"{limit:,}" if limit else t("unlimited"))
    c3.metric(t("runs_this_month"), usage["runs"])
    if limit:
        st.progress(min(usage["tokens_used"] / limit, 1.0), text=t("since", date=fmt_time(usage["month_start"])[:10]))
    providers = usage.get("provider_usage") or []
    if providers:
        st.caption(t("provider_usage_help"))
        st.dataframe(
            [
                {
                    t("purpose"): t(f"provider_purpose_{row['purpose']}"),
                    t("model"): row["model"],
                    t("tokens"): row["tokens"],
                    t("requests"): row["requests"],
                }
                for row in providers
            ],
            hide_index=True,
        )


def _settings_form(s: dict, admin: bool) -> None:
    locked = not admin
    with st.form("ai_settings"):
        enabled = st.toggle(t("ai_enabled"), value=s["enabled"], disabled=locked)
        name = st.text_input(t("assistant_name"), value=s["assistant_name"], disabled=locked)
        prompt = st.text_area(
            t("business_prompt"), value=s["system_prompt"], height=220, disabled=locked, help=t("business_prompt_help")
        )
        providers = [None, *s.get("providers", [])]
        if s.get("provider") and s["provider"] not in providers:
            providers.append(s["provider"])  # chosen earlier, no longer set up on the server
        c0, c1, c2, c3 = st.columns(4)
        provider = c0.selectbox(
            t("provider"),
            providers,
            index=providers.index(s.get("provider")),
            format_func=lambda p: t("default") if p is None else PROVIDER_NAMES.get(p, p),
            disabled=locked,
            help=t("provider_help"),
        )
        model = c1.text_input(t("model"), value=s["model"] or "", disabled=locked, help=t("model_help"))
        effort = c2.selectbox(
            t("effort"),
            EFFORTS,
            index=EFFORTS.index(s["effort"]) if s["effort"] in EFFORTS else 0,
            format_func=lambda e: t("default") if e is None else e,
            disabled=locked,
        )
        limit = c3.number_input(
            t("monthly_token_limit"),
            min_value=0,
            value=s["monthly_token_limit"] or 0,
            step=10_000,
            disabled=locked,
            help=t("monthly_token_limit_help"),
        )
        if st.form_submit_button(t("save"), type="primary", disabled=locked):
            changes = {
                "enabled": enabled,
                "assistant_name": name,
                "system_prompt": prompt,
                "provider": provider,
                "model": model.strip() or None,
            }
            if effort:
                changes["effort"] = effort
            if limit:
                changes["monthly_token_limit"] = int(limit)
            if call(api.update_settings, changes, success=t("saved")):
                st.rerun()


def _tools() -> None:
    """Which AI tools team members may use when the AI drafts for them (ai.manage)."""
    st.subheader(t("ai_tools"))
    st.caption(t("ai_tools_help"))
    tools = call(api.list_tools) or []
    subjects = call(api.access_subjects)
    for tool in tools:
        staff = "staff" in tool["audiences"]
        who = " · ".join(t(f"tool_for_{a}") for a in tool["audiences"])
        lock = f" · :orange-badge[🔒 {t('restricted')}]" if tool["restricted"] else ""
        with st.expander(f"`{tool['name']}` · {who}{lock}"):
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


def render() -> None:
    st.title(t("ai_settings"))
    _usage()
    settings = call(api.get_settings)
    if settings is None:
        return
    admin = can("ai.manage")
    if not admin:
        st.info(t("admin_only_edit"))
    _settings_form(settings, admin)
    if admin:
        _tools()
