"""The agent loop as a LangGraph graph.

    START → model ─┬─ tools ──→ model      (the model asked for tools; each runs through execute_tool)
                   ├─ model                (the provider paused a long turn; send it again)
                   ├─ refused → END        (the model declined; agent._save hands off to a human)
                   ├─ limit → END          (AI_MAX_TOOL_ITERATIONS model calls without an answer)
                   └─ answer ─┬─ END
                              └─ approval ──→ model   (a refund above the AI limit: pause until staff
                                                       decide, then tell the model the decision)

The approval step calls LangGraph's `interrupt()` after the model has written its holding reply.
The run is saved by the TenantCheckpointer (thread `run:<AiRun id>`) and resumed with
`Command(resume=decision)` from POST /api/ai/runs/{id}/approval; an approved refund is filed then.

Tools run through our `execute_tool`, never LangChain's ToolNode, so the pre-tool hooks (tool
access, identity checks, refund limits) and structured errors apply to every call.

Nothing here touches the database: tools open their own sessions, and the caller loads and saves
the run in short sessions before and after (agent._prepare / agent._save). Per-run objects that
can't be graph state (the ToolContext, the tool definitions, the token count) travel in the
runtime context, so the token count survives a failed run.
"""

import json
import operator
import time
from dataclasses import dataclass, field
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from app.core import metrics, tracing
from app.features.ai import llm
from app.features.ai.tools import ToolContext, execute_tool, file_refund


class AgentState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], operator.add]
    finish: str  # the last model call's normalised finish reason (llm.TOOLS, llm.DONE, ...)
    calls: int  # model calls so far
    reply: str
    status: str  # completed | refused | error
    error: str | None
    approval: dict | None  # a refund waiting for staff (tools.refund_request shape)


@dataclass
class AgentRun:
    """Runtime context of one run."""

    tools: ToolContext
    ref: llm.ModelRef
    definitions: list[dict]
    effort: str
    max_tokens: int
    max_calls: int
    refusal_fallback: bool
    usage: llm.TokenUsage = field(default_factory=llm.TokenUsage)
    # Timed steps of this run (model calls, tools, the approval wait), for the run log (AiRun.steps).
    steps: list[dict] = field(default_factory=list)
    finish: str | None = None  # the last model call's normalised finish reason


async def call_model(state: AgentState, runtime: Runtime[AgentRun]) -> AgentState:
    run = runtime.context
    started = time.perf_counter()
    try:
        reply = await llm.complete(
            run.ref,
            state["messages"],
            max_tokens=run.max_tokens,
            effort=run.effort,
            tools=run.definitions,
            cache=True,
            refusal_fallback=run.refusal_fallback,
        )
    except Exception as e:
        run.steps.append({"kind": "model", "ms": _ms(started), "error": type(e).__name__})
        raise
    run.usage += reply.usage
    run.finish = reply.finish
    u = reply.usage
    run.steps.append(
        {
            "kind": "model",
            "ms": _ms(started),
            "finish": reply.finish,
            "input": u.input,
            "output": u.output,
            "cache_read": u.cache_read,
            "cache_write": u.cache_write,
        }
    )
    update: AgentState = {"messages": [reply.message], "finish": reply.finish, "calls": state.get("calls", 0) + 1}
    if reply.finish == llm.REFUSED:
        update["error"] = reply.refusal or "Model declined to answer"
    return update


async def run_tools(state: AgentState, runtime: Runtime[AgentRun]) -> AgentState:
    last = state["messages"][-1]
    assert isinstance(last, AIMessage)
    ctx = runtime.context.tools
    results: list[BaseMessage] = []
    for call in last.tool_calls:
        started = time.perf_counter()
        attrs = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": call["name"]}
        if tracing.capture_content():
            attrs["gen_ai.tool.call.arguments"] = tracing.content(call["args"])
        with tracing.span(f"execute_tool {call['name']}", attrs) as current:
            text, is_error = await execute_tool(ctx, call["name"], call["args"])
            step = {"kind": "tool", "name": call["name"], "ms": _ms(started), "ok": not is_error}
            current.set_attribute("ai.tool.ok", not is_error)
            metrics.tool_call(call["name"], not is_error)
            if is_error:
                step["error_category"] = _error_category(text)
                current.set_attribute("error.type", step["error_category"] or "tool_error")
        runtime.context.steps.append(step)
        results.append(ToolMessage(text, tool_call_id=call["id"], status="error" if is_error else "success"))
    update: AgentState = {"messages": results}
    if ctx.pending_approval is not None:  # the refund_limit hook asked for staff approval
        update["approval"] = {**ctx.pending_approval, "requested_at": time.time()}
        ctx.pending_approval = None
    return update


async def approval(state: AgentState, runtime: Runtime[AgentRun]) -> AgentState:
    """Pause until staff decide; then file the refund if approved and tell the model."""
    refund = state["approval"]
    decision = interrupt({"kind": "refund", "refund": refund})  # resumed with {"approve", "note", "by"}
    ctx = runtime.context.tools
    refund = {k: v for k, v in refund.items() if k != "requested_at"}
    waited = round(time.time() - state["approval"].get("requested_at", time.time()))
    runtime.context.steps.append(
        {"kind": "approval", "decision": "approved" if decision.get("approve") else "declined", "waited_s": waited}
    )
    what = f"the refund of {refund['amount']:.2f} {refund['currency']}"
    if decision.get("approve"):
        await file_refund(ctx, refund, approved_by=decision.get("by"))
        ctx.log.append({"tool": "request_refund", "input": refund, "ok": True, "approved_by": decision.get("by")})
        text = f"The team approved {what}, and it has been filed for processing."
    else:
        text = f"The team declined {what}. It was not filed."
    if decision.get("note"):
        text += f" Note from the team: {decision['note']}"
    text += " Tell the customer in a short message. Don't promise a date."
    message = HumanMessage(f"<staff_decision>\n{text}\n</staff_decision>")
    return {"messages": [message], "approval": None, "calls": 0}  # the model gets a fresh round budget


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def _error_category(text: str) -> str | None:
    try:
        return json.loads(text).get("error_category")
    except (ValueError, AttributeError):
        return None


def answer(state: AgentState) -> AgentState:  # done, or cut off by max_tokens
    return {"reply": llm.text_of(state["messages"][-1]), "status": "completed"}


def refused(state: AgentState) -> AgentState:
    return {"status": "refused"}


def limit(state: AgentState) -> AgentState:
    return {"status": "error", "error": "Tool iteration limit reached"}


def after_model(state: AgentState, runtime: Runtime[AgentRun]) -> str:
    finish = state["finish"]
    if finish == llm.REFUSED:
        return "refused"
    last = state["messages"][-1]
    wants_more = finish == llm.PAUSED or (finish == llm.TOOLS and bool(getattr(last, "tool_calls", None)))
    if not wants_more:
        return "answer"
    if state["calls"] >= runtime.context.max_calls:
        return "limit"
    return "tools" if finish == llm.TOOLS else "model"


def after_answer(state: AgentState) -> str:
    return "approval" if state.get("approval") else END


def build() -> StateGraph:
    g = StateGraph(AgentState, context_schema=AgentRun)
    g.add_node("model", call_model)
    g.add_node("tools", run_tools)
    g.add_node("answer", answer)
    g.add_node("refused", refused)
    g.add_node("limit", limit)
    g.add_node("approval", approval)
    g.add_edge(START, "model")
    g.add_conditional_edges("model", after_model, ["tools", "model", "answer", "refused", "limit"])
    g.add_edge("tools", "model")
    g.add_conditional_edges("answer", after_answer, ["approval", END])
    g.add_edge("approval", "model")
    for node in ("refused", "limit"):
        g.add_edge(node, END)
    return g


_GRAPH = build()
AGENT = _GRAPH.compile()  # runs that never pause (drafts, evals)


def _config(run: AgentRun, thread_id: str | None) -> dict:
    # Each round is two steps (model, tools) plus the closing steps; the graph stops itself at
    # max_calls, so this limit is only a backstop.
    config: dict = {"recursion_limit": 2 * run.max_calls + 8}
    if thread_id:
        config["configurable"] = {"thread_id": thread_id}
    return config


async def run_agent(
    run: AgentRun,
    messages: list[BaseMessage],
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    thread_id: str | None = None,
) -> AgentState:
    """Run the loop until it ends or pauses ("__interrupt__" in the result; needs a checkpointer).
    Raises what the model or a tool raised; `run.usage` keeps the tokens used until then."""
    with _agent_span(run, resumed=False):
        if checkpointer is None:
            return await AGENT.ainvoke({"messages": messages, "calls": 0}, context=run, config=_config(run, None))
        return await _GRAPH.compile(checkpointer=checkpointer).ainvoke(
            {"messages": messages, "calls": 0},
            context=run,
            config=_config(run, thread_id),
            durability="exit",  # one write when the run pauses or ends
        )


async def resume_agent(
    run: AgentRun, decision: dict, *, checkpointer: BaseCheckpointSaver, thread_id: str
) -> AgentState:
    """Continue a paused run with the staff decision (the approval step resets the call count)."""
    graph = _GRAPH.compile(checkpointer=checkpointer)
    with _agent_span(run, resumed=True):
        return await graph.ainvoke(
            Command(resume=decision),
            context=run,
            config=_config(run, thread_id),
            durability="exit",
        )


def _agent_span(run: AgentRun, *, resumed: bool):
    return tracing.span(
        "invoke_agent",
        {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.provider.name": run.ref.provider,
            "gen_ai.request.model": run.ref.model,
            "ai.resumed": resumed,
        },
    )
