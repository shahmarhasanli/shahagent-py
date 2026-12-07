"""API keys: a list on the left; the selected key on the right with Setup (scope, permissions,
limits, revoke), Webhook (URL, signing secret, test, deliveries) and Usage (recent runs, how to call
the API). Same master-detail layout as Workflows. Backend: app/features/api_keys.

A new key and a new webhook secret are shown once, right after they are made, then never again.
"""

import json
from datetime import UTC, datetime, time

import streamlit as st

from core.i18n import t
from core.ui import call, can, fmt_time
from features.api_keys import api

_SELECTED = "ak_selected"  # session key: a key id, "new", or None
_SHOW_ONCE = "ak_show_once"  # session key: {"key_id", "label", "value"} to show after a create/rotate
KEY_PERMISSIONS = ["knowledge.read", "contacts.read", "conversations.read"]  # app/features/api_keys/service.py
STATUS_DOTS = {"active": "🟢", "revoked": "⛔", "expired": "⌛"}
DELIVERY_ICONS = {"delivered": "✅", "pending": "⏳", "failed": "❌"}


def _deleted(key_id: str) -> bool:
    """The delete endpoint answers 204 (None), and `call` returns None on errors too."""
    api.delete_key(key_id)
    return True


def _show_once(key_id: str, label: str, value: str) -> None:
    st.session_state[_SHOW_ONCE] = {"key_id": key_id, "label": label, "value": value}


def _secret_box(key_id: str) -> None:
    shown = st.session_state.get(_SHOW_ONCE)
    if not shown or shown["key_id"] != key_id:
        return
    with st.container(border=True):
        st.warning(t("ak_copy_now"), icon="🔐")
        st.markdown(f"**{t(shown['label'])}**")
        st.code(shown["value"], language=None)
        if st.button(t("ak_copied"), key=f"ak_copied_{key_id}"):
            st.session_state.pop(_SHOW_ONCE, None)
            st.rerun()


def _expiry_value(on: bool, day) -> str | None:
    if not on or day is None:
        return None
    return datetime.combine(day, time(23, 59), tzinfo=UTC).isoformat()


def _scope_inputs(prefix: str, flows: list[dict], key: dict | None, locked: bool) -> dict:
    """Name, workflows, permissions, rate limit and expiry; returns the request body."""
    name = st.text_input(t("ak_name"), value=(key or {}).get("name", ""), placeholder="CRM", disabled=locked)
    every = st.toggle(
        t("ak_all_workflows"), value=(key or {}).get("all_workflows", False), disabled=locked, key=f"{prefix}_all"
    )
    names = {w["id"]: w["name"] for w in flows}
    chosen = [w for w in (key or {}).get("workflow_ids", []) if w in names]
    picked = st.multiselect(
        t("ak_workflows"),
        list(names),
        default=chosen,
        format_func=lambda i: names[i],
        disabled=locked,
        help=t("ak_workflows_help"),
        key=f"{prefix}_flows",
    )
    st.markdown(f"**{t('ak_permissions')}**")
    st.caption(t("ak_permissions_help"))
    held = set((key or {}).get("permissions", []))
    permissions = []
    for p in KEY_PERMISSIONS:
        mine = can(p)
        label = t("permission_" + p.replace(".", "_")) + ("" if mine else f" · {t('ak_not_yours')}")
        if st.checkbox(label, value=p in held, disabled=locked or not mine, key=f"{prefix}_perm_{p}"):
            permissions.append(p)
    c0, c1 = st.columns(2)
    limit = c0.number_input(
        t("ak_rate_limit"),
        0,
        6000,
        value=(key or {}).get("rate_limit_per_minute") or 0,
        help=t("ak_rate_limit_help"),
        disabled=locked,
        key=f"{prefix}_limit",
    )
    current = (key or {}).get("expires_at")
    expires_on = c1.toggle(t("ak_expires"), value=bool(current), disabled=locked, key=f"{prefix}_exp_on")
    day = c1.date_input(
        t("ak_expires_on"),
        value=datetime.fromisoformat(current).date() if current else None,
        disabled=locked,
        key=f"{prefix}_exp_day",
    )
    return {
        "name": name.strip(),
        "all_workflows": every,
        "workflow_ids": [] if every else picked,
        "permissions": permissions,
        "rate_limit_per_minute": int(limit) or None,
        "expires_at": _expiry_value(expires_on, day),
    }


# ---------- list ----------


def _rail(keys: list[dict]) -> None:
    st.markdown(f"**{t('ak_rail_title')}**")
    if st.button(f"＋ {t('ak_new')}", use_container_width=True):
        st.session_state[_SELECTED] = "new"
        st.rerun()
    if not keys:
        st.caption(t("ak_none"))
        return
    for k in keys:
        label = f"{STATUS_DOTS.get(k['status'], '')} {k['name']}  ·  {k['prefix']}…"
        kind = "primary" if st.session_state.get(_SELECTED) == k["id"] else "secondary"
        if st.button(label, key=f"ak_pick_{k['id']}", use_container_width=True, type=kind):
            st.session_state[_SELECTED] = k["id"]
            st.rerun()
    st.caption(t("ak_dots_hint"))


def _new(flows: list[dict]) -> None:
    st.subheader(t("ak_create_title"))
    st.caption(t("ak_create_hint"))
    with st.form("ak_new"):
        body = _scope_inputs("ak_new", flows, None, False)
        if st.form_submit_button(t("ak_create"), type="primary"):
            created = call(api.create_key, body, success=t("ak_created"))
            if created:
                _show_once(created["id"], "ak_your_key", created["key"])
                st.session_state[_SELECTED] = created["id"]
                st.rerun()


# ---------- detail ----------


def _setup(key: dict, flows: list[dict]) -> None:
    locked = key["status"] == "revoked"
    if locked:
        st.info(t("ak_revoked_note"))
    with st.form(f"ak_setup_{key['id']}"):
        body = _scope_inputs(f"ak_edit_{key['id']}", flows, key, locked)
        if not locked and st.form_submit_button(t("ak_save"), type="primary"):
            if call(api.update_key, key["id"], body, success=t("ak_saved")):
                st.rerun()
    with st.expander(f"⚠️ {t('ak_danger_zone')}"):
        if not locked:
            st.caption(t("ak_revoke_help"))
            sure = st.checkbox(t("ak_revoke_confirm"), key=f"ak_revoke_sure_{key['id']}")
            if st.button(t("ak_revoke"), key=f"ak_revoke_{key['id']}", disabled=not sure, type="primary"):
                if call(api.revoke_key, key["id"], success=t("ak_revoked")):
                    st.rerun()
        else:
            st.caption(t("ak_delete_help"))
            if st.button(t("ak_delete"), key=f"ak_delete_{key['id']}"):
                if call(_deleted, key["id"], success=t("ak_deleted")):
                    st.session_state[_SELECTED] = None
                    st.rerun()


def _webhook(key: dict) -> None:
    st.caption(t("ak_webhook_help"))
    locked = key["status"] == "revoked"
    with st.form(f"ak_hook_{key['id']}"):
        url = st.text_input(
            t("ak_webhook_url"),
            value=key["webhook_url"] or "",
            placeholder="https://crm.example.com/hooks/shahagent",
            disabled=locked,
        )
        if not locked and st.form_submit_button(t("ak_save"), type="primary"):
            saved = call(api.update_key, key["id"], {"webhook_url": url.strip() or None}, success=t("ak_saved"))
            if saved:
                if saved.get("webhook_secret"):
                    _show_once(key["id"], "ak_signing_secret", saved["webhook_secret"])
                st.rerun()
    if not key["webhook_url"]:
        return
    c0, c1 = st.columns(2)
    if c0.button(f"📨 {t('ak_send_test')}", key=f"ak_test_{key['id']}", use_container_width=True):
        result = call(api.test_webhook, key["id"])
        if result and result["ok"]:
            st.success(t("ak_test_ok", status=result["status_code"]))
        elif result:
            st.error(t("ak_test_failed", error=result["error"]))
    if c1.button(f"🔄 {t('ak_rotate')}", key=f"ak_rotate_{key['id']}", use_container_width=True, disabled=locked):
        rotated = call(api.rotate_webhook_secret, key["id"], success=t("ak_rotated"))
        if rotated:
            _show_once(key["id"], "ak_signing_secret", rotated["webhook_secret"])
            st.rerun()
    st.caption(t("ak_signature_help"))
    deliveries = call(api.list_deliveries, key["id"]) or []
    st.markdown(f"**{t('ak_deliveries')}**")
    if not deliveries:
        st.caption(t("ak_no_deliveries"))
        return
    st.dataframe(
        [
            {
                t("ak_col_time"): fmt_time(d["created_at"]),
                t("ak_col_event"): d["event"],
                t("ak_col_status"): f"{DELIVERY_ICONS.get(d['status'], '')} {t('ak_delivery_' + d['status'])}",
                t("ak_col_attempts"): d["attempts"],
                t("ak_col_answer"): d["last_error"] or d["last_status_code"] or "",
            }
            for d in deliveries
        ],
        hide_index=True,
        use_container_width=True,
    )
    retryable = [d for d in deliveries if d["status"] != "delivered"]
    if retryable:
        c2, c3 = st.columns([3, 1])
        picked = c2.selectbox(
            t("ak_retry_pick"),
            [d["id"] for d in retryable],
            format_func=lambda i: next(
                f"{fmt_time(d['created_at'])} · {d['event']}" for d in retryable if d["id"] == i
            ),
            key=f"ak_retry_pick_{key['id']}",
        )
        if c3.button(t("ak_retry"), key=f"ak_retry_{key['id']}", use_container_width=True):
            if call(api.retry_delivery, picked, success=t("ak_retry_queued")):
                st.rerun()


def _usage(key: dict, flows: list[dict]) -> None:
    st.markdown(t("ak_last_used", when=fmt_time(key["last_used_at"]) if key["last_used_at"] else t("ak_never")))
    allowed = [w for w in flows if key["all_workflows"] or w["id"] in key["workflow_ids"]]
    base = api.public_api_url()
    st.markdown(f"**{t('ak_how_to_call')}**")
    if allowed:
        wf = allowed[0]
        body = json.dumps({"input": {f["name"]: "..." for f in wf["input_fields"]}, "wait": 20})
        st.code(
            f"curl -X POST {base}/workflows/{wf['slug']}/runs \\\n"
            f'  -H "Authorization: Bearer {key["prefix"]}..." \\\n'
            '  -H "Content-Type: application/json" \\\n'
            f"  -d '{body}'",
            language="bash",
        )
    st.caption(t("ak_how_to_call_help", base=base))
    runs = call(api.key_runs, key["id"]) or []
    st.markdown(f"**{t('ak_recent_runs')}**")
    if not runs:
        st.caption(t("ak_no_runs"))
        return
    st.dataframe(
        [
            {
                t("ak_col_time"): fmt_time(r["created_at"]),
                t("ak_col_workflow"): r["workflow_name"],
                t("ak_col_status"): t("ak_run_" + r["status"]),
                t("ak_col_tokens"): r["billed_tokens"],
            }
            for r in runs
        ],
        hide_index=True,
        use_container_width=True,
    )


def _detail(key: dict, flows: list[dict]) -> None:
    st.subheader(key["name"])
    st.markdown(f"`{key['prefix']}…` · {STATUS_DOTS.get(key['status'], '')} {t('ak_status_' + key['status'])}")
    _secret_box(key["id"])
    setup, hook, usage = st.tabs([f"⚙️ {t('ak_tab_setup')}", f"📨 {t('ak_tab_webhook')}", f"📈 {t('ak_tab_usage')}"])
    with setup:
        _setup(key, flows)
    with hook:
        _webhook(key)
    with usage:
        _usage(key, flows)


def render() -> None:
    st.title(t("api_keys"))
    st.caption(t("api_keys_subtitle"))
    keys = call(api.list_keys) or []
    flows = call(api.list_workflows) or []
    left, right = st.columns([1, 3])
    with left:
        _rail(keys)
    with right:
        selected = st.session_state.get(_SELECTED)
        if selected == "new":
            _new(flows)
            return
        if not any(k["id"] == selected for k in keys):
            st.info(t("ak_empty_state") if not keys else t("ak_select"))
            return
        _detail(next(k for k in keys if k["id"] == selected), flows)
