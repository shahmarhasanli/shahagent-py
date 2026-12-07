"""Staff inbox: conversation list, thread, replies, internal notes and AI takeover.

The API's inbox stream is SSE, which Streamlit can't hold open, so the list and the open
thread refresh with `st.fragment(run_every=...)`. Only the fragment reruns, not the page.
"""

import streamlit as st

from core.i18n import t
from core.ui import call, can, fmt_time
from features.conversations import api

STATUSES = ["open", "pending_human", "closed"]
AVATARS = {"contact": "user", "ai": "assistant", "employee": "🧑‍💼", "system": "⚙️"}


def _select(conv_id: str) -> None:
    st.session_state["selected_conversation"] = conv_id


@st.fragment(run_every=10)
def conversation_list() -> None:
    status = st.selectbox(
        t("status"),
        options=[None, *STATUSES],
        format_func=lambda s: t("all") if s is None else t(f"status_{s}"),
        key="inbox_status",
    )
    convs = call(api.list_conversations, status) or []
    if not convs:
        st.caption(t("no_conversations"))
        return
    selected = st.session_state.get("selected_conversation")
    if selected not in {c["id"] for c in convs}:
        selected = convs[0]["id"]
        st.session_state["selected_conversation"] = selected
    for c in convs:
        label = c["title"] or t("untitled_conversation")
        flags = ("🔇 " if c["is_ai_muted"] else "") + ("🙋 " if c["status"] == "pending_human" else "")
        st.button(
            f"{flags}{label}\n\n{t('channel_' + c['channel'])} · {fmt_time(c['last_activity_at'])}",
            key=f"conv_{c['id']}",
            use_container_width=True,
            type="primary" if c["id"] == selected else "secondary",
            on_click=_select,
            args=(c["id"],),
        )


def _refund_card(m: dict, decided: set[str]) -> None:
    """Approve / decline a refund the AI is waiting on (refunds.approve)."""
    run_id = m["meta"]["run_id"]
    if run_id in decided:
        st.caption(t("refund_decided"))
        return
    if not can("refunds.approve"):
        st.caption(t("refund_waiting"))
        return
    note = st.text_input(t("refund_note"), key=f"refund_note_{run_id}", placeholder=t("refund_note_placeholder"))
    approve_col, decline_col = st.columns(2)
    for col, approve, label in ((approve_col, True, "refund_approve"), (decline_col, False, "refund_decline")):
        if col.button(t(label), key=f"refund_{label}_{run_id}", type="primary" if approve else "secondary"):
            with st.spinner(t("refund_resuming")):
                if call(api.decide_refund, run_id, approve, note.strip(), success=t("refund_done")):
                    st.rerun()


@st.fragment(run_every=4)
def thread(conv_id: str) -> None:
    messages = call(api.list_messages, conv_id) or []
    decided = {
        (m.get("meta") or {}).get("run_id")
        for m in messages
        if (m.get("meta") or {}).get("event") == "refund_approval_decided"
    }
    with st.container(height=480):
        if not messages:
            st.caption(t("no_messages"))
        for m in messages:
            with st.chat_message(AVATARS.get(m["sender_type"], "user")):
                note = f" · 🔒 {t('internal_note')}" if m["is_internal"] else ""
                st.caption(f"{t('sender_' + m['sender_type'])}{note} · {fmt_time(m['created_at'])}")
                if m["is_internal"]:
                    st.info(m["body"])
                    if (m.get("meta") or {}).get("event") == "refund_approval":
                        _refund_card(m, decided)
                else:
                    st.markdown(m["body"])


def _header(conv: dict, replier: bool) -> None:
    conv_id = conv["id"]
    head, status_col, mute_col = st.columns([3, 2, 2], vertical_alignment="bottom")
    head.subheader(conv["title"] or t("untitled_conversation"))
    if not replier:
        status_col.caption(t(f"status_{conv['status']}"))
        return
    new_status = status_col.selectbox(
        t("status"),
        STATUSES,
        index=STATUSES.index(conv["status"]),
        format_func=lambda s: t(f"status_{s}"),
        key=f"status_{conv_id}",
    )
    muted = mute_col.toggle(t("ai_muted"), value=conv["is_ai_muted"], key=f"mute_{conv_id}", help=t("ai_muted_help"))
    changes = {}
    if new_status != conv["status"]:
        changes["status"] = new_status
    if muted != conv["is_ai_muted"]:
        changes["is_ai_muted"] = muted
    if changes and call(api.update_conversation, conv_id, **changes, success=t("saved")):
        st.rerun()


def _draft_controls(conv_id: str, body_key: str) -> None:
    """Draft with AI: fills the reply box with a draft written as this member (their tools and
    knowledge). Runs before the reply box is drawn, so it can set the box's text."""
    instruction_col, button_col = st.columns([4, 1], vertical_alignment="bottom")
    instruction = instruction_col.text_input(
        t("draft_instruction"), key=f"draft_instruction_{conv_id}", placeholder=t("draft_instruction_placeholder")
    )
    if button_col.button(t("draft_with_ai"), key=f"draft_{conv_id}", use_container_width=True):
        with st.spinner(t("ai_thinking")):
            result = call(api.ai_draft, conv_id, instruction)
        if result:
            st.session_state[body_key] = result["draft"]
            st.session_state[f"draft_sources_{conv_id}"] = result["sources"]
            if result["status"] != "completed" or not result["draft"]:
                st.warning(t("draft_failed"))
    sources = st.session_state.get(f"draft_sources_{conv_id}") or []
    if sources:
        st.caption(t("draft_sources") + ": " + ", ".join(s["title"] for s in sources))
        if any(s["visibility"] == "internal" for s in sources):
            st.warning(t("draft_uses_internal"))


def _composer(conv_id: str) -> None:
    reply_tab, simulate_tab = st.tabs([t("reply"), t("simulate_customer")])
    body_key = f"reply_body_{conv_id}"
    if can("ai.draft"):
        with reply_tab:
            _draft_controls(conv_id, body_key)
    with reply_tab, st.form(f"reply_{conv_id}", clear_on_submit=True):
        body = st.text_area(t("message"), height=120, key=body_key)
        internal = st.checkbox(t("internal_note"), help=t("internal_note_help"))
        if st.form_submit_button(t("send"), type="primary") and body.strip():
            call(api.send_staff_message, conv_id, body, internal)
            st.session_state.pop(f"draft_sources_{conv_id}", None)
            st.rerun()
    with simulate_tab:
        st.caption(t("simulate_help"))
        with st.form(f"simulate_{conv_id}", clear_on_submit=True):
            sim_body = st.text_area(t("customer_message"), height=90)
            auto = st.checkbox(t("auto_reply"), value=True)
            if st.form_submit_button(t("send_as_customer")) and sim_body.strip():
                call(api.ingest_customer_message, conv_id, sim_body, auto)
                st.rerun()


def _ai_runs(conv_id: str, replier: bool) -> None:
    with st.expander(t("ai_runs")):
        if replier and st.button(t("reply_with_ai_now")):
            with st.spinner(t("ai_thinking")):
                if call(api.ai_reply_now, conv_id) is None:
                    st.caption(t("ai_no_reply"))
        runs = call(api.list_ai_runs, conv_id) or []
        if not runs:
            st.caption(t("no_ai_runs"))
            return
        st.dataframe(
            [
                {
                    t("time"): fmt_time(r["created_at"]),
                    # A subagent's run sits under the run that called it.
                    t("model"): ("↳ " if r.get("parent_run_id") else "") + r["model"],
                    t("status"): r["status"],
                    t("input_tokens"): r["input_tokens"],
                    t("output_tokens"): r["output_tokens"],
                    t("cache_read_tokens"): r["cache_read_tokens"],
                    t("cache_write_tokens"): r.get("cache_write_tokens", 0),
                    t("duration"): f"{(r.get('duration_ms') or 0) / 1000:.1f} s",
                    t("model_calls"): r.get("model_calls", 0),
                    t("tool_calls"): ", ".join(
                        f"{c.get('tool', '?')}{'' if c.get('ok') else ' ✗'}" for c in r["tool_calls"]
                    ),
                    t("error"): r["error"] or "",
                }
                for r in _nested(runs)
            ],
            hide_index=True,
            use_container_width=True,
        )
        timed = [r for r in runs if r.get("steps")]
        if timed:
            run = timed[0]
            st.caption(t("run_steps", time=fmt_time(run["created_at"])))
            st.dataframe([_step_row(step) for step in run["steps"]], hide_index=True, use_container_width=True)


def _nested(runs: list[dict]) -> list[dict]:
    """Runs in their order, each followed by the subagent runs it started."""
    ids = {r["id"] for r in runs}
    children: dict[str, list[dict]] = {}
    for r in runs:
        if r.get("parent_run_id") in ids:
            children.setdefault(r["parent_run_id"], []).append(r)
    out = []
    for r in runs:
        if r.get("parent_run_id") not in ids:
            out.append(r)
            out.extend(sorted(children.get(r["id"], []), key=lambda c: c["created_at"]))
    return out


def _step_row(step: dict) -> dict:
    if step["kind"] == "model":
        detail = step.get("finish") or step.get("error") or ""
        tokens = f"{step.get('input', 0)} / {step.get('output', 0)}"
    elif step["kind"] == "tool":
        detail = step.get("name", "") + ("" if step.get("ok") else f" ✗ {step.get('error_category') or ''}")
        tokens = ""
    else:  # approval
        detail = t(f"step_{step.get('decision', 'approval')}")
        tokens = ""
    waited = f"{step['waited_s']} s" if "waited_s" in step else f"{step.get('ms', 0)} ms"
    return {
        t("step"): t(f"step_kind_{step['kind']}"),
        t("step_detail"): detail,
        t("step_time"): waited,
        t("step_tokens"): tokens,
    }


def render() -> None:
    st.title(t("inbox"))
    left, right = st.columns([1, 3])
    replier = can("conversations.reply")
    with left:
        if replier:
            with st.popover(t("new_conversation"), use_container_width=True):
                with st.form("new_conv", clear_on_submit=True):
                    title = st.text_input(t("title"))
                    if st.form_submit_button(t("create")):
                        conv = call(api.create_conversation, title or None)
                        if conv:
                            _select(conv["id"])
                            st.rerun()
        conversation_list()
    with right:
        conv_id = st.session_state.get("selected_conversation")
        conv = call(api.get_conversation, conv_id) if conv_id else None
        if conv is None:
            st.info(t("pick_conversation"))
            return
        _header(conv, replier)
        thread(conv_id)
        if replier:
            _composer(conv_id)
        _ai_runs(conv_id, replier)
