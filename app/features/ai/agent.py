"""Conversation agent: replies to customer messages using Claude + tenant-scoped tools.

Port of the .NET AiConversationResponder, simplified. Flow per inbound customer message:
  1. prepare (short DB session): skip if AI is off/muted, the latest customer turn is already
     answered, or the monthly token budget is spent; otherwise snapshot what the prompt needs
  2. tool loop against the Messages API, holding no DB session (tools open their own)
  3. save (short DB session): record the AiRun; post the reply unless staff took over meanwhile

`draft_reply` is the staff side: it writes a reply for a team member to edit and send, acting as
that member (their tools and the knowledge they may read), and posts nothing.
"""

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime

import anthropic

from app.config import get_settings
from app.core.events import broker
from app.core.tenancy import tenant_session
from app.features.ai.models import AiRun, RunPurpose
from app.features.ai.service import get_ai_settings, monthly_usage
from app.features.ai.tools import Actor, ToolContext, blocked_by_rules, execute_tool, tools_for
from app.features.conversations.models import Message, SenderType
from app.features.conversations.service import add_message, get_conversation, recent_messages
from app.features.knowledge.models import RetrievalSource
from app.features.workspaces.models import Tenant

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"

BASE_SYSTEM_PROMPT = """\
You are {assistant_name}, the customer-facing assistant for {business_name}. You chat with \
customers through the business's website chat and other messaging channels.

How to work:
- Answer questions about the business only from the knowledge base (search_knowledge_base) or \
from what is already in this conversation. If you cannot find the answer, say so plainly and \
offer to connect the customer with a team member; never invent prices, policies, or availability.
- When the customer shares their name, email, phone, or preferred language, save it with \
update_contact_details.
- Hand off to a human (handoff_to_human) straight away when the customer asks for a person. Also \
hand off when the policy doesn't cover their request or you can't make progress. If they are upset \
but you can solve the problem, acknowledge it and offer to solve it; hand off if they still want a \
person.
- Before a refund, verify the customer with verify_customer using the email and phone number they \
type in this chat. Never reveal or hint at the details on file.
- If a message raises several issues, handle each one (calling tools together when they don't \
depend on each other), then answer them all in one reply.
- Tool errors are JSON. If is_retryable is true, you may retry once. For a validation error, fix the \
input instead of repeating it. For a business or permission error, don't retry: follow the message \
and tell the customer in your own words (use customer_message when given).
- Reply in the customer's language. Keep replies short and conversational, the way a helpful \
person types in a chat window: plain text, no markdown headings or tables.
- Messages labelled "[Staff]" in the history were written to the customer by a team member. \
Stay consistent with them and do not repeat what they already said.
"""

DRAFT_SYSTEM_PROMPT = """\
You help a team member at {business_name} reply to a customer. Write the next message the team \
member could send to the customer in this conversation. They will read and edit it before sending.

How to work:
- Base facts about the business only on the knowledge base (search_knowledge_base) or on what is \
already in the conversation. If the answer isn't there, write a reply that says the team will check \
and come back, and never invent prices, policies or availability.
- Some knowledge may be for staff only. Don't copy internal details (costs, salaries, internal \
procedures) into the reply unless the team member's instruction asks for it.
- Write in the customer's language, in the voice of the business, short and plain, the way a \
helpful person types in a chat window: no markdown headings or tables.
- Answer with the message only: no preamble, no notes to the team member.
"""


class DraftBudgetExceeded(Exception):
    pass


class NothingToDraft(Exception):
    pass


# Per-process lock so one conversation never gets two concurrent replies.
# With several workers, replace with a Redis lock (see README).
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        key = get_settings().anthropic_api_key
        # With no key in settings, the SDK resolves credentials itself (env vars, `ant auth login` profile).
        _client = anthropic.AsyncAnthropic(api_key=key) if key else anthropic.AsyncAnthropic()
    return _client


@dataclass
class Prepared:
    """Everything the Claude loop needs, copied out of the DB so no session stays open."""

    model: str
    effort: str
    system: list[dict]
    messages: list[dict]
    contact_id: str | None


def build_system_prompt(
    *,
    assistant_name: str,
    business_name: str,
    business_prompt: str,
    contact_details: dict,
    memory: str | None,
    instruction_override: str | None,
) -> list[dict]:
    """Stable part first (cache-friendly), then per-conversation context."""
    stable = BASE_SYSTEM_PROMPT.format(assistant_name=assistant_name, business_name=business_name)
    if business_prompt.strip():
        stable += f"\nInstructions from the business:\n{business_prompt.strip()}\n"

    context_lines = [f"Today's date: {datetime.now(UTC).date().isoformat()}"]
    if contact_details is not None:
        context_lines.append(
            "Known customer details: " + (", ".join(f"{k}={v}" for k, v in contact_details.items()) or "none yet")
        )
    if memory:
        context_lines.append("Facts you saved earlier in this conversation:\n" + memory)
    if instruction_override:
        context_lines.append("Extra instructions for this conversation:\n" + instruction_override)
    return [{"type": "text", "text": stable}, {"type": "text", "text": "\n".join(context_lines)}]


def history_to_messages(history: list[Message]) -> list[dict]:
    """Map stored messages to alternating user/assistant turns, starting and ending with user."""
    turns: list[dict] = []
    for m in history:
        if m.is_internal or m.sender_type == SenderType.system:
            continue
        if m.sender_type == SenderType.contact:
            role, text = "user", m.body
        elif m.sender_type == SenderType.employee:
            role, text = "assistant", f"[Staff] {m.body}"
        else:
            role, text = "assistant", m.body
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] += "\n\n" + text
        else:
            turns.append({"role": role, "content": text})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    while turns and turns[-1]["role"] != "user":
        turns.pop()
    return turns


def _text_of(content) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text").strip()


def _new_run(tenant_id: str, conversation_id: str | None, model: str, status: str, error: str | None = None) -> AiRun:
    return AiRun(
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        model=model,
        status=status,
        error=error,
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        tool_calls=[],
    )


async def respond(tenant_id: str, conversation_id: str) -> Message | None:
    """Entry point for background tasks and the manual 'reply now' endpoint."""
    async with _locks[conversation_id]:
        try:
            prepared = await _prepare(tenant_id, conversation_id)
            if prepared is None:
                return None
            broker.publish(f"conv:{conversation_id}", "typing", {"active": True})
            run, reply_text, ctx = await _run_claude(tenant_id, conversation_id, prepared)
            return await _save(tenant_id, conversation_id, run, reply_text, ctx)
        finally:
            broker.publish(f"conv:{conversation_id}", "typing", {"active": False})


async def _prepare(tenant_id: str, conversation_id: str) -> Prepared | None:
    s = get_settings()
    async with tenant_session(tenant_id) as db:
        conversation = await get_conversation(db, conversation_id)
        if conversation is None or conversation.is_ai_muted:
            return None
        ai = await get_ai_settings(db, tenant_id)
        if not ai.enabled:
            return None

        history = await recent_messages(db, conversation_id, s.ai_history_messages)
        visible = [m for m in history if not m.is_internal and m.sender_type != SenderType.system]
        if not visible or visible[-1].sender_type != SenderType.contact:
            return None  # latest customer turn already answered (or nothing to answer)
        messages = history_to_messages(history)
        if not messages:
            return None

        model = ai.model or s.ai_model
        usage = await monthly_usage(db, ai)
        if usage.exceeded:
            db.add(_new_run(tenant_id, conversation_id, model, "budget_exceeded", "Monthly AI token limit reached"))
            await db.commit()
            await add_message(
                db,
                conversation,
                sender_type=SenderType.system,
                body="AI did not reply: this workspace has used its monthly AI token limit. Please reply manually.",
                is_internal=True,
            )
            return None

        tenant = await db.get(Tenant, tenant_id)
        contact = conversation.contact
        contact_details = (
            {k: getattr(contact, k) for k in ("name", "email", "phone", "language") if getattr(contact, k)}
            if contact is not None
            else None
        )
        system = build_system_prompt(
            assistant_name=ai.assistant_name,
            business_name=tenant.name if tenant else "the business",
            business_prompt=ai.system_prompt,
            contact_details=contact_details,
            memory=conversation.ai_memory,
            instruction_override=conversation.ai_instruction_override,
        )
        return Prepared(
            model=model,
            effort=ai.effort or s.ai_effort,
            system=system,
            messages=messages,
            contact_id=conversation.contact_id,
        )


async def answer_question(tenant_id: str, question: str) -> tuple[str, AiRun]:
    """How the customer AI would answer `question` as the first message of a new conversation,
    with only the knowledge base tool (nothing is saved, handed off or sent). For evaluations;
    the caller records the run's tokens."""
    s = get_settings()
    async with tenant_session(tenant_id) as db:
        ai = await get_ai_settings(db, tenant_id)
        tenant = await db.get(Tenant, tenant_id)
        prepared = Prepared(
            model=ai.model or s.ai_model,
            effort=ai.effort or s.ai_effort,
            system=build_system_prompt(
                assistant_name=ai.assistant_name,
                business_name=tenant.name if tenant else "the business",
                business_prompt=ai.system_prompt,
                contact_details=None,
                memory=None,
                instruction_override=None,
            ),
            messages=[{"role": "user", "content": question}],
            contact_id=None,
        )
    run, text, _ = await _run_claude(
        tenant_id, None, prepared, tool_names=("search_knowledge_base",), search_source=RetrievalSource.EVAL
    )
    run.purpose = RunPurpose.KNOWLEDGE_EVAL
    return text, run


# ---------- staff drafts ----------


def _transcript(history: list[Message]) -> str:
    """The conversation as plain text for the drafting model (internal notes and system lines left out)."""
    names = {SenderType.contact: "Customer", SenderType.employee: "Team", SenderType.ai: "AI assistant"}
    lines = [f"{names[m.sender_type]}: {m.body}" for m in history if not m.is_internal and m.sender_type in names]
    return "\n\n".join(lines)


async def draft_reply(
    tenant_id: str, conversation_id: str, actor: Actor, instruction: str | None = None
) -> tuple[str, AiRun, dict[str, str]]:
    """A reply for `actor` to edit and send. Posts nothing; records the run (purpose draft) against
    the workspace's token budget. Returns (draft, run, sources: document id -> title)."""
    s = get_settings()
    async with tenant_session(tenant_id) as db:
        conversation = await get_conversation(db, conversation_id)
        if conversation is None:
            raise NothingToDraft("Conversation not found")
        ai = await get_ai_settings(db, tenant_id)
        if (await monthly_usage(db, ai)).exceeded:
            raise DraftBudgetExceeded
        transcript = _transcript(await recent_messages(db, conversation_id, s.ai_history_messages))
        instruction = (instruction or "").strip()
        if not transcript and not instruction:
            raise NothingToDraft("The conversation has no messages yet; add an instruction to draft one.")
        tenant = await db.get(Tenant, tenant_id)
        stable = DRAFT_SYSTEM_PROMPT.format(business_name=tenant.name if tenant else "the business")
        if ai.system_prompt.strip():
            stable += f"\nInstructions from the business:\n{ai.system_prompt.strip()}\n"
        prompt = f"<conversation>\n{transcript or '(no messages yet)'}\n</conversation>"
        if instruction:
            prompt += f"\n<instruction_from_team_member>\n{instruction}\n</instruction_from_team_member>"
        prompt += "\nWrite the next message to the customer."
        prepared = Prepared(
            model=ai.model or s.ai_model,
            effort=ai.effort or s.ai_effort,
            system=[{"type": "text", "text": stable}],
            messages=[{"role": "user", "content": prompt}],
            contact_id=conversation.contact_id,
        )
        blocked = await blocked_by_rules(db, actor)
    run, text, ctx = await _run_claude(tenant_id, conversation_id, prepared, actor=actor, blocked=blocked)
    run.purpose = RunPurpose.DRAFT
    run.acting_user_id = actor.user_id
    async with tenant_session(tenant_id) as db:
        db.add(run)
        await db.commit()
        await db.refresh(run)
    return text, run, ctx.sources


async def _run_claude(
    tenant_id: str,
    conversation_id: str | None,
    p: Prepared,
    *,
    tool_names: tuple[str, ...] | None = None,
    search_source: str = RetrievalSource.AI,
    actor: Actor | None = None,
    blocked: frozenset[str] = frozenset(),
) -> tuple[AiRun, str, ToolContext]:
    """`actor`: the staff member a staff run acts for; None for customer runs. `blocked`: tools the
    workspace's rules keep from that member."""
    s = get_settings()
    offered = tools_for(actor, tool_names, blocked)
    ctx = ToolContext(
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        contact_id=p.contact_id,
        search_source=search_source,
        actor=actor,
        allowed=frozenset(t.name for t in offered),
    )
    tools = [t.definition() for t in offered]
    run = _new_run(tenant_id, conversation_id, p.model, "running")
    messages = p.messages
    extra: dict = {"betas": [FALLBACK_BETA], "fallbacks": "default"} if s.ai_refusal_fallback else {}
    reply_text = ""
    try:
        for _ in range(s.ai_max_tool_iterations):
            response = await get_client().beta.messages.create(
                model=p.model,
                max_tokens=s.ai_max_tokens,
                system=p.system,
                messages=messages,
                tools=tools,
                output_config={"effort": p.effort},
                cache_control={"type": "ephemeral"},
                **extra,
            )
            usage = response.usage
            run.input_tokens += usage.input_tokens or 0
            run.output_tokens += usage.output_tokens or 0
            run.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0

            if response.stop_reason == "refusal":
                details = getattr(response, "stop_details", None)
                run.status = "refused"
                run.error = getattr(details, "explanation", None) or "Model declined to answer"
                break
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason == "tool_use" and tool_uses:
                messages.append({"role": "assistant", "content": response.content})
                results = []
                for block in tool_uses:
                    text, is_error = await execute_tool(ctx, block.name, block.input)
                    result = {"type": "tool_result", "tool_use_id": block.id, "content": text}
                    if is_error:
                        result["is_error"] = True
                    results.append(result)
                messages.append({"role": "user", "content": results})
                continue
            # end_turn / max_tokens / stop_sequence
            reply_text = _text_of(response.content)
            run.status = "completed"
            break
        else:
            run.status, run.error = "error", "Tool iteration limit reached"
    except anthropic.APIStatusError as e:
        log.warning("Claude API error for conversation %s: %s", conversation_id, e)
        run.status, run.error = "error", f"{e.status_code}: {e.message}"
    except anthropic.APIConnectionError as e:
        log.warning("Claude connection error for conversation %s: %s", conversation_id, e)
        run.status, run.error = "error", "Could not reach the Claude API"
    except Exception as e:  # e.g. missing credentials (TypeError from the SDK), tool bugs
        log.exception("AI run failed for conversation %s", conversation_id)
        run.status, run.error = "error", f"{type(e).__name__}: {e}"
    run.tool_calls = ctx.log
    return run, reply_text, ctx


async def _save(tenant_id: str, conversation_id: str, run: AiRun, reply_text: str, ctx: ToolContext) -> Message | None:
    if run.status == "refused" and not ctx.handed_off:
        # Don't leave the customer hanging: route to a human instead.
        await execute_tool(ctx, "handoff_to_human", {"reason": "AI declined to answer this request."})
        run.tool_calls = ctx.log
        reply_text = reply_text or "Thanks for your message. A member of our team will get back to you shortly."

    async with tenant_session(tenant_id) as db:
        db.add(run)
        await db.commit()
        if not reply_text:
            return None
        conversation = await get_conversation(db, conversation_id)
        if conversation is None:
            return None
        if conversation.is_ai_muted and not ctx.handed_off:
            # Staff took over while Claude was generating; their reply wins.
            run.error = "Reply discarded: staff took over during generation"
            await db.commit()
            return None
        return await add_message(
            db, conversation, sender_type=SenderType.ai, body=reply_text, meta={"ai_run_id": run.id, "model": run.model}
        )
