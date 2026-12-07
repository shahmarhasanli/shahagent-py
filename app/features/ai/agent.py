"""Conversation agent: replies to customer messages using Claude + tenant-scoped tools.

Port of the .NET AiConversationResponder, simplified. Flow per inbound customer message:
  1. prepare (short DB session): skip if AI is off/muted, the latest customer turn is already
     answered, or the monthly token budget is spent; otherwise snapshot what the prompt needs
  2. tool loop (the LangGraph graph in graph.py, models through llm.py), holding no DB session
     (tools open their own)
  3. save (short DB session): record the AiRun; post the reply unless staff took over meanwhile

A refund above the AI limit pauses a customer reply (graph.py, `approval`): the holding reply is
posted, the run is saved as `awaiting_approval` with its graph state (checkpoints.py), and
`decide_refund` resumes it when a team member approves or declines.

`draft_reply` is the staff side: it writes a reply for a team member to edit and send, acting as
that member (their tools and the knowledge they may read), and posts nothing.
"""

import asyncio
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from sqlalchemy import update

from app.config import get_settings
from app.core import metrics, observability
from app.core.events import broker
from app.core.tenancy import tenant_session
from app.db import new_id
from app.features.ai import llm
from app.features.ai.checkpoints import TenantCheckpointer
from app.features.ai.graph import AgentRun, resume_agent, run_agent
from app.features.ai.models import AiRun, RunPurpose
from app.features.ai.service import add_usage, get_ai_settings, monthly_usage, workspace_model
from app.features.ai.tools import (
    EVENT_REFUND_APPROVAL,
    EVENT_REFUND_DECIDED,
    SUBAGENT,
    TOOLS,
    Actor,
    Tool,
    ToolContext,
    blocked_by_rules,
    execute_tool,
    provided_tools,
    tools_for,
)
from app.features.conversations.models import Message, SenderType
from app.features.conversations.service import add_message, get_conversation, recent_messages
from app.features.knowledge.models import RetrievalSource
from app.features.workspaces.models import Tenant

log = logging.getLogger(__name__)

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
- A <staff_decision> message comes from the team, not the customer: tell the customer the outcome it \
gives, in their language.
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
    def __init__(self, limit: str = "monthly AI token limit"):
        super().__init__(f"The {limit} is used up")


class NothingToDraft(Exception):
    pass


class ApprovalNotFound(Exception):
    pass


class ApprovalNotPending(Exception):
    """Already decided, expired, or not a run waiting for approval."""


APPROVAL_STATUS = "awaiting_approval"
TIMEOUT_STATUS = "timeout"


# Per-process lock so one conversation never gets two concurrent replies.
# With several workers, replace with a Redis lock (see README).
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


@dataclass
class Prepared:
    """Everything the model loop needs, copied out of the DB so no session stays open."""

    model: str  # "provider:model" or a bare model id for AI_PROVIDER
    effort: str
    system: list[str]  # stable part first, so it caches
    messages: list[dict]  # {"role": "user" | "assistant", "content": str}
    contact_id: str | None
    extra: list[Tool] = field(default_factory=list)  # the workspace's provided tools (MCP, API)


def build_system_prompt(
    *,
    assistant_name: str,
    business_name: str,
    business_prompt: str,
    contact_details: dict,
    memory: str | None,
    instruction_override: str | None,
) -> list[str]:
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
    return [stable, "\n".join(context_lines)]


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


def _new_run(tenant_id: str, conversation_id: str | None, model: str, status: str, error: str | None = None) -> AiRun:
    ref = llm.ModelRef.parse(model)
    return AiRun(
        id=new_id(),  # known before the run starts: a paused run's graph state is saved under it
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        provider=ref.provider,
        model=ref.model,
        status=status,
        error=error,
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        billed_tokens=0,
        duration_ms=0,
        model_calls=0,
        steps=[],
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
            approvals = get_settings().ai_refund_approvals
            run, reply_text, ctx = await _run_model(tenant_id, conversation_id, prepared, approvals=approvals)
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

        model = workspace_model(ai)
        usage = await monthly_usage(db, ai)
        if usage.exceeded:
            limit = usage.describe_limit()
            db.add(_new_run(tenant_id, conversation_id, model, "budget_exceeded", f"{limit.capitalize()} reached"))
            await db.commit()
            await add_message(
                db,
                conversation,
                sender_type=SenderType.system,
                body=f"AI did not reply: this workspace has reached its {limit}. Please reply manually.",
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
            extra=await provided_tools(db),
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
            model=workspace_model(ai),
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
    run, text, _ = await _run_model(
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
        usage = await monthly_usage(db, ai)
        if usage.exceeded:
            raise DraftBudgetExceeded(usage.describe_limit())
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
            model=workspace_model(ai),
            effort=ai.effort or s.ai_effort,
            system=[stable],
            messages=[{"role": "user", "content": prompt}],
            contact_id=conversation.contact_id,
            extra=await provided_tools(db),
        )
        blocked = await blocked_by_rules(db, actor)
    run, text, ctx = await _run_model(tenant_id, conversation_id, prepared, actor=actor, blocked=blocked)
    run.purpose = RunPurpose.DRAFT
    run.acting_user_id = actor.user_id
    async with tenant_session(tenant_id) as db:
        db.add(run)
        await db.commit()
        await db.refresh(run)
    return text, run, ctx.sources


# ---------- subagents ----------


@dataclass
class SubagentResult:
    """What a subagent run gives back to the tool that started it."""

    status: str  # completed | refused | error | timeout | budget_exceeded
    text: str = ""
    error: str | None = None
    run_id: str | None = None
    model: str | None = None
    tool_calls: int = 0
    billed_tokens: int = 0
    duration_ms: int = 0
    outputs: list[dict] = field(default_factory=list)  # the tool results it got (partial results)
    tool_log: list[dict] = field(default_factory=list)  # its tool calls, as saved on its run


async def run_subagent(
    parent: ToolContext,
    *,
    system: str,
    prompt: str,
    tool_names: tuple[str, ...],
    model: str | None = None,
    effort: str | None = None,
    max_calls: int | None = None,
    max_tokens: int | None = None,
    timeout_s: float | None = None,
) -> SubagentResult:
    """Run a narrowed agent for a tool call of `parent`: the same workspace, conversation, contact and
    actor (so the same tools and rules: a customer run's subagent gets customer tools only), only
    `tool_names`, and no approval pauses. Another subagent is never offered to it. Its run is saved
    with purpose subagent and `parent_run_id`, and counts towards the workspace's monthly limits.
    No DB session is open while it runs."""
    prepared = await _load_task(
        parent.tenant_id,
        system=system,
        prompt=prompt,
        model=model,
        effort=effort,
        contact_id=parent.contact_id,
        subagents=False,
    )
    if isinstance(prepared, str):
        return SubagentResult(status="budget_exceeded", error=prepared)
    parent_log_id = observability.run_id.get()
    try:
        run, text, ctx = await _run_model(
            parent.tenant_id,
            parent.conversation_id,
            prepared,
            tool_names=tuple(tool_names),
            search_source=parent.search_source,
            actor=parent.actor,
            blocked=parent.blocked,
            max_calls=max_calls,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
        )
    finally:
        observability.run_id.set(parent_log_id)  # the parent's later log lines keep its own id
    run.purpose = RunPurpose.SUBAGENT
    run.parent_run_id = parent.run_id
    run.acting_user_id = parent.actor.user_id if parent.actor else None
    async with tenant_session(parent.tenant_id) as db:
        db.add(run)
        await db.commit()
    return SubagentResult(
        status=run.status,
        text=text,
        error=run.error,
        run_id=run.id,
        model=run.model,
        tool_calls=len(ctx.log),
        billed_tokens=run.billed_tokens or 0,
        duration_ms=run.duration_ms or 0,
        outputs=ctx.outputs,
        tool_log=ctx.log,
    )


async def _load_task(
    tenant_id: str,
    *,
    system: str,
    prompt: str,
    model: str | None,
    effort: str | None,
    contact_id: str | None,
    subagents: bool,
) -> Prepared | str:
    """What a narrowed run (a subagent, a workflow step) needs, read in one short session. Returns
    the reason instead when a monthly AI limit is reached. `subagents`: offer subagents among the
    workspace's tools (never to a subagent itself: no nesting)."""
    s = get_settings()
    async with tenant_session(tenant_id) as db:
        ai = await get_ai_settings(db, tenant_id)
        usage = await monthly_usage(db, ai)
        if usage.exceeded:
            return f"The workspace's {usage.describe_limit()} is reached"
        extra = [t for t in await provided_tools(db) if subagents or t.source != SUBAGENT]
    return Prepared(
        model=model or workspace_model(ai),
        effort=effort or ai.effort or s.ai_effort,
        system=[system],
        messages=[{"role": "user", "content": prompt}],
        contact_id=contact_id,
        extra=extra,
    )


# ---------- tasks (workflow steps) ----------


@dataclass
class TaskResult:
    """What a task run gives back to the module that started it."""

    status: str  # completed | refused | error | timeout | budget_exceeded
    text: str = ""
    output: dict | None = None  # with an output schema: the JSON result
    error: str | None = None
    run_id: str | None = None
    model: str | None = None
    billed_tokens: int = 0
    duration_ms: int = 0
    tool_log: list[dict] = field(default_factory=list)  # its tool calls, as saved on its run


async def run_task(
    tenant_id: str,
    *,
    actor: Actor | None,
    system: str,
    prompt: str,
    tool_names: tuple[str, ...] = (),
    blocked: frozenset[str] = frozenset(),
    model: str | None = None,
    effort: str | None = None,
    max_calls: int | None = None,
    max_tokens: int | None = None,
    timeout_s: float | None = None,
    output_schema: dict | None = None,
    workflow_run_id: str | None = None,
) -> TaskResult:
    """Run the agent for a job with no conversation (a workflow's AI step), acting as `actor` with
    only `tool_names` (subagents included) and the workspace's tool rules for them (`blocked`).

    With `output_schema` the result is JSON: one structured call when there are no tools, otherwise
    the agent loop and then one structured call that turns its answer into the schema; both calls
    count on the same run. The run is saved with purpose workflow and `workflow_run_id`, and counts
    towards the monthly limits. No DB session is open while it runs."""
    prepared = await _load_task(
        tenant_id, system=system, prompt=prompt, model=model, effort=effort, contact_id=None, subagents=True
    )
    if isinstance(prepared, str):
        return TaskResult(status="budget_exceeded", error=prepared)
    caller_log_id = observability.run_id.get()
    tool_log: list[dict] = []
    output = None
    try:
        if tool_names or output_schema is None:
            run, text, ctx = await _run_model(
                tenant_id,
                None,
                prepared,
                tool_names=tuple(tool_names),
                actor=actor,
                blocked=blocked,
                max_calls=max_calls,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
            )
            tool_log = ctx.log
        else:
            run, text = _new_run(tenant_id, None, prepared.model, "completed"), ""
            observability.run_id.set(run.id)
        if output_schema is not None and run.status == "completed":
            output = await _structured_answer(run, prepared, text, output_schema, max_tokens, timeout_s)
    finally:
        observability.run_id.set(caller_log_id)
    run.purpose = RunPurpose.WORKFLOW
    run.workflow_run_id = workflow_run_id
    run.acting_user_id = actor.user_id if actor else None
    async with tenant_session(tenant_id) as db:
        db.add(run)
        await db.commit()
    return TaskResult(
        status=run.status,
        text=text,
        output=output,
        error=run.error,
        run_id=run.id,
        model=run.model,
        billed_tokens=run.billed_tokens or 0,
        duration_ms=run.duration_ms or 0,
        tool_log=tool_log,
    )


async def _structured_answer(
    run: AiRun, p: Prepared, text: str, schema: dict, max_tokens: int | None, timeout_s: float | None
) -> dict | None:
    """One structured call on the run: the task itself (no answer yet) or its answer as JSON. Sets
    the run's status on failure and returns None."""
    s = get_settings()
    ref = llm.ModelRef.parse(p.model)
    # LangChain needs a title (the output's name) on a JSON schema; callers needn't know that.
    schema = {"title": "result", "description": "The result of the task.", **schema}
    messages = [llm.profile(ref.provider).system_message(p.system), *to_messages(p.messages)]
    if text:
        messages += [
            AIMessage(text),
            HumanMessage("Give that answer as JSON in the required format, using only what is above."),
        ]
    started = time.perf_counter()
    try:
        data, usage = await asyncio.wait_for(
            llm.structured(ref, messages, schema, max_tokens=max_tokens or s.ai_max_tokens, effort=p.effort),
            timeout_s,
        )
    except TimeoutError:
        run.status, run.error = TIMEOUT_STATUS, f"Stopped after {timeout_s:g} seconds"
        return None
    except Exception as e:  # provider errors, no structured output for this provider, bad JSON
        if not isinstance(e, ValueError):
            log.warning("Structured answer failed: %s", type(e).__name__)
        run.status, run.error = "error", str(e) if isinstance(e, ValueError) else llm.describe(e)
        return None
    finally:
        ms = round((time.perf_counter() - started) * 1000)
        run.duration_ms = (run.duration_ms or 0) + ms
        run.model_calls = (run.model_calls or 0) + 1
    add_usage(run, usage)
    run.steps = [
        *(run.steps or []),
        {"kind": "model", "ms": ms, "finish": "structured", "input": usage.input, "output": usage.output},
    ]
    run.status, run.error = "completed", None
    return data


def to_messages(turns: list[dict]) -> list[BaseMessage]:
    return [HumanMessage(t["content"]) if t["role"] == "user" else AIMessage(t["content"]) for t in turns]


async def _run_model(
    tenant_id: str,
    conversation_id: str | None,
    p: Prepared,
    *,
    tool_names: tuple[str, ...] | None = None,
    search_source: str = RetrievalSource.AI,
    actor: Actor | None = None,
    blocked: frozenset[str] = frozenset(),
    approvals: bool = False,
    max_calls: int | None = None,
    max_tokens: int | None = None,
    timeout_s: float | None = None,
) -> tuple[AiRun, str, ToolContext]:
    """`actor`: the staff member a staff run acts for; None for customer runs. `blocked`: tools the
    workspace's rules keep from that member. `approvals`: the run may pause for staff approval
    (its state is checkpointed under `run:<run id>`). `max_calls`, `max_tokens`: override the
    server's AI_MAX_TOOL_ITERATIONS and AI_MAX_TOKENS. `timeout_s`: stop the run (status timeout)."""
    s = get_settings()
    offered = tools_for(actor, tool_names, blocked, p.extra)
    run = _new_run(tenant_id, conversation_id, p.model, "running")
    ctx = ToolContext(
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        contact_id=p.contact_id,
        search_source=search_source,
        actor=actor,
        allowed=frozenset(t.name for t in offered),
        extra={t.name: t for t in offered if t.name not in TOOLS},
        approvals=approvals,
        run_id=run.id,
        blocked=blocked,
    )
    ref = llm.ModelRef.parse(p.model)
    agent_run = AgentRun(
        tools=ctx,
        ref=ref,
        definitions=[t.definition() for t in offered],
        effort=p.effort,
        max_tokens=max_tokens or s.ai_max_tokens,
        max_calls=max_calls or s.ai_max_tool_iterations,
        refusal_fallback=s.ai_refusal_fallback,
    )
    checkpointer = TenantCheckpointer(tenant_id) if approvals else None
    thread_id = f"run:{run.id}"
    reply_text = ""
    started = time.perf_counter()
    try:
        observability.run_id.set(run.id)  # on log lines of this run (and of the tasks it starts)
        system = llm.profile(ref.provider).system_message(p.system)
        out = await asyncio.wait_for(
            run_agent(agent_run, [system, *to_messages(p.messages)], checkpointer=checkpointer, thread_id=thread_id),
            timeout_s,
        )
        reply_text = _finish(run, out, ctx)
    except TimeoutError:
        run.status, run.error = TIMEOUT_STATUS, f"Stopped after {timeout_s:g} seconds"
    except Exception as e:  # provider errors, missing credentials, tool bugs
        _failed(run, e, conversation_id)
    if checkpointer is not None and run.status != APPROVAL_STATUS:
        await checkpointer.adelete_thread(thread_id)  # only paused runs keep their state
    add_usage(run, agent_run.usage)
    add_timing(run, agent_run, started)
    run.tool_calls = ctx.log
    metrics.run_finished(run.purpose, run.provider, run.model, run.status, run.duration_ms / 1000)
    return run, reply_text, ctx


def add_timing(run: AiRun, agent_run: AgentRun, started: float) -> None:
    """Add this part of a run (the whole run, or a resumed part) to its duration and steps."""
    run.duration_ms = (run.duration_ms or 0) + round((time.perf_counter() - started) * 1000)
    run.model_calls = (run.model_calls or 0) + sum(1 for step in agent_run.steps if step["kind"] == "model")
    run.finish = agent_run.finish or run.finish
    run.steps = [*(run.steps or []), *agent_run.steps]


def _finish(run: AiRun, out: dict, ctx: ToolContext) -> str:
    """Copy a finished or paused graph result onto the run; returns the reply text."""
    if out.get("__interrupt__"):
        run.status, run.error = APPROVAL_STATUS, None
        approval = out.get("approval") or {}
        ctx.pending_approval = {k: v for k, v in approval.items() if k != "requested_at"} or None
    else:
        run.status, run.error = out["status"], out.get("error")
    return out.get("reply", "")


def _failed(run: AiRun, e: Exception, conversation_id: str | None) -> None:
    if llm.is_model_error(e):
        log.warning("Model error for conversation %s: %s", conversation_id, e)
    else:
        log.exception("AI run failed for conversation %s", conversation_id)
    run.status, run.error = "error", llm.describe(e)


async def _post_reply(db, conversation, run: AiRun, reply_text: str, ctx: ToolContext) -> Message | None:
    if not reply_text:
        return None
    if conversation.is_ai_muted and not ctx.handed_off:
        # Staff took over while the model was generating; their reply wins.
        run.error = "Reply discarded: staff took over during generation"
        await db.commit()
        return None
    return await add_message(
        db, conversation, sender_type=SenderType.ai, body=reply_text, meta={"ai_run_id": run.id, "model": run.model}
    )


def _approval_note(run: AiRun, refund: dict) -> str:
    return (
        f"Refund waiting for approval: {refund['amount']:.2f} {refund['currency']}. "
        f"Reference: {refund['reference'] or '-'}. Reason: {refund['reason']}. "
        "The AI told the customer a colleague is reviewing it. Approve or decline it here; the AI then "
        "tells the customer."
    )


async def _save(tenant_id: str, conversation_id: str, run: AiRun, reply_text: str, ctx: ToolContext) -> Message | None:
    if run.status == "refused" and not ctx.handed_off:
        # Don't leave the customer hanging: route to a human instead.
        await execute_tool(ctx, "handoff_to_human", {"reason": "AI declined to answer this request."})
        run.tool_calls = ctx.log
        reply_text = reply_text or "Thanks for your message. A member of our team will get back to you shortly."

    async with tenant_session(tenant_id) as db:
        db.add(run)
        await db.commit()
        conversation = await get_conversation(db, conversation_id)
        if conversation is None:
            return None
        if run.status == APPROVAL_STATUS and ctx.pending_approval:
            refund = ctx.pending_approval
            await add_message(
                db,
                conversation,
                sender_type=SenderType.system,
                body=_approval_note(run, refund),
                is_internal=True,
                meta={"event": EVENT_REFUND_APPROVAL, "run_id": run.id, **refund},
            )
        return await _post_reply(db, conversation, run, reply_text, ctx)


# ---------- staff decisions on paused runs ----------


def _resume_context(
    tenant_id: str, conversation_id: str, contact_id: str | None, run: AiRun, extra: list[Tool]
) -> ToolContext:
    """A paused customer run's tools: the customer tools, with the workspace's provided tools as
    they are now (one unpublished meanwhile is no longer offered)."""
    offered = tools_for(None, None, frozenset(), extra)
    return ToolContext(
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        contact_id=contact_id,
        log=list(run.tool_calls or []),
        allowed=frozenset(t.name for t in offered),
        extra={t.name: t for t in offered if t.name not in TOOLS},
        approvals=True,
    )


async def _expire(
    tenant_id: str, run_id: str, conversation_id: str, ctx: ToolContext, *, by_user_id: str | None
) -> None:
    """A claimed approval that waited too long: hand the conversation to a human, drop the saved
    state and close the inbox card."""
    s = get_settings()
    await execute_tool(
        ctx, "handoff_to_human", {"reason": f"A refund waited more than {s.ai_approval_ttl_hours} hours for approval."}
    )
    await TenantCheckpointer(tenant_id).adelete_thread(f"run:{run_id}")
    async with tenant_session(tenant_id) as db:
        run = await db.get(AiRun, run_id)
        run.status, run.error, run.tool_calls = "approval_expired", "Approval not decided in time", ctx.log
        await db.commit()
        await add_message(
            db,
            await get_conversation(db, conversation_id),
            sender_type=SenderType.system,
            body=f"Refund approval expired after {s.ai_approval_ttl_hours} hours; a team member takes over.",
            is_internal=True,
            meta={"event": EVENT_REFUND_DECIDED, "run_id": run_id, "approved": None, "by": by_user_id},
        )


async def expire_approval(tenant_id: str, run_id: str) -> bool:
    """Expire one overdue approval (the maintenance worker). Uses the same claim as a decision, so
    a decision or another worker process racing it can't act twice. Returns whether it expired."""
    cutoff = datetime.now(UTC) - timedelta(hours=get_settings().ai_approval_ttl_hours)
    async with tenant_session(tenant_id) as db:
        run = await db.get(AiRun, run_id)
        if run is None or run.conversation_id is None:
            return False
        conversation_id = run.conversation_id
    async with _locks[conversation_id]:
        async with tenant_session(tenant_id) as db:
            claimed = await db.execute(
                update(AiRun)
                .where(AiRun.id == run_id, AiRun.status == APPROVAL_STATUS, AiRun.created_at < cutoff)
                .values(status="resuming")
            )
            await db.commit()
            if claimed.rowcount == 0:
                return False
            run = await db.get(AiRun, run_id)
            conversation = await get_conversation(db, conversation_id)
            contact_id = conversation.contact_id if conversation else None
            extra = await provided_tools(db)
        observability.run_id.set(run_id)
        await _expire(
            tenant_id,
            run_id,
            conversation_id,
            _resume_context(tenant_id, conversation_id, contact_id, run, extra),
            by_user_id=None,
        )
        return True


async def decide_refund(
    tenant_id: str, run_id: str, *, approve: bool, note: str | None, by_user_id: str, by_name: str
) -> tuple[AiRun, Message | None]:
    """Resume a run paused for refund approval with a team member's decision. Approved: the refund
    is filed. Either way the AI tells the customer. A decision after AI_APPROVAL_TTL_HOURS hands
    the conversation to a human instead and raises ApprovalNotPending."""
    s = get_settings()
    async with tenant_session(tenant_id) as db:
        run = await db.get(AiRun, run_id)
        if run is None or run.conversation_id is None:
            raise ApprovalNotFound
        conversation_id = run.conversation_id

    async with _locks[conversation_id]:
        async with tenant_session(tenant_id) as db:
            # Claim the run, so a second decision (another tab, another member) gets a 409.
            claimed = await db.execute(
                update(AiRun).where(AiRun.id == run_id, AiRun.status == APPROVAL_STATUS).values(status="resuming")
            )
            await db.commit()
            if claimed.rowcount == 0:
                raise ApprovalNotPending("This refund was already decided.")
            run = await db.get(AiRun, run_id)
            conversation = await get_conversation(db, conversation_id)
            ai = await get_ai_settings(db, tenant_id)
            effort = ai.effort or s.ai_effort
            expired = run.created_at < datetime.now(UTC) - timedelta(hours=s.ai_approval_ttl_hours)
            contact_id = conversation.contact_id if conversation else None
            extra = await provided_tools(db)

        ctx = _resume_context(tenant_id, conversation_id, contact_id, run, extra)
        checkpointer = TenantCheckpointer(tenant_id)
        thread_id = f"run:{run_id}"
        if expired:
            await _expire(tenant_id, run_id, conversation_id, ctx, by_user_id=by_user_id)
            raise ApprovalNotPending("The approval expired, so the conversation was handed to a team member.")

        async with tenant_session(tenant_id) as db:
            conversation = await get_conversation(db, conversation_id)
            outcome = "approved" if approve else "declined"
            body = f"Refund {outcome} by {by_name}." + (f" Note: {note}" if note else "")
            await add_message(
                db,
                conversation,
                sender_type=SenderType.system,
                body=body,
                is_internal=True,
                meta={"event": EVENT_REFUND_DECIDED, "run_id": run_id, "approved": approve, "by": by_user_id},
            )

        ref = llm.ModelRef(run.provider or s.ai_provider, run.model)
        agent_run = AgentRun(
            tools=ctx,
            ref=ref,
            definitions=[t.definition() for t in tools_for(None, None, frozenset(), extra)],
            effort=effort,
            max_tokens=s.ai_max_tokens,
            max_calls=s.ai_max_tool_iterations,
            refusal_fallback=s.ai_refusal_fallback,
        )
        broker.publish(f"conv:{conversation_id}", "typing", {"active": True})
        started = time.perf_counter()
        observability.run_id.set(run_id)
        try:
            decision = {"approve": approve, "note": note, "by": by_name}
            out = await resume_agent(agent_run, decision, checkpointer=checkpointer, thread_id=thread_id)
            reply_text = _finish(run, out, ctx)
        except Exception as e:
            _failed(run, e, conversation_id)
            reply_text = ""
        finally:
            broker.publish(f"conv:{conversation_id}", "typing", {"active": False})
        if run.status != APPROVAL_STATUS:
            await checkpointer.adelete_thread(thread_id)

        async with tenant_session(tenant_id) as db:
            saved = await db.get(AiRun, run_id)
            saved.status, saved.error = run.status, run.error
            add_usage(saved, agent_run.usage)
            add_timing(saved, agent_run, started)
            saved.tool_calls = ctx.log
            await db.commit()
            conversation = await get_conversation(db, conversation_id)
            message = await _post_reply(db, conversation, saved, reply_text, ctx) if conversation else None
            await db.refresh(saved)
            return saved, message
