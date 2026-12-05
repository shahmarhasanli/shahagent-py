"""The agent loop as a LangGraph graph.

    START → model ─┬─ tools ──→ model      (the model asked for tools; each runs through execute_tool)
                   ├─ model                (the provider paused a long turn; send it again)
                   ├─ refused → END        (the model declined; agent._save hands off to a human)
                   ├─ limit → END          (AI_MAX_TOOL_ITERATIONS model calls without an answer)
                   └─ answer → END

Tools run through our `execute_tool`, never LangChain's ToolNode, so the pre-tool hooks (tool
access, identity checks, refund limits) and structured errors apply to every call.

Nothing here touches the database: tools open their own sessions, and the caller loads and saves
the run in short sessions before and after (agent._prepare / agent._save). Per-run objects that
can't be graph state (the ToolContext, the tool definitions, the token count) travel in the
runtime context, so the token count survives a failed run.
"""

import operator
from dataclasses import dataclass, field
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.features.ai import llm
from app.features.ai.tools import ToolContext, execute_tool


class AgentState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], operator.add]
    finish: str  # the last model call's normalised finish reason (llm.TOOLS, llm.DONE, ...)
    calls: int  # model calls so far
    reply: str
    status: str  # completed | refused | error
    error: str | None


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


async def call_model(state: AgentState, runtime: Runtime[AgentRun]) -> AgentState:
    run = runtime.context
    reply = await llm.complete(
        run.ref,
        state["messages"],
        max_tokens=run.max_tokens,
        effort=run.effort,
        tools=run.definitions,
        cache=True,
        refusal_fallback=run.refusal_fallback,
    )
    run.usage += reply.usage
    update: AgentState = {"messages": [reply.message], "finish": reply.finish, "calls": state.get("calls", 0) + 1}
    if reply.finish == llm.REFUSED:
        update["error"] = reply.refusal or "Model declined to answer"
    return update


async def run_tools(state: AgentState, runtime: Runtime[AgentRun]) -> AgentState:
    last = state["messages"][-1]
    assert isinstance(last, AIMessage)
    results: list[BaseMessage] = []
    for call in last.tool_calls:
        text, is_error = await execute_tool(runtime.context.tools, call["name"], call["args"])
        results.append(ToolMessage(text, tool_call_id=call["id"], status="error" if is_error else "success"))
    return {"messages": results}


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


def build() -> StateGraph:
    g = StateGraph(AgentState, context_schema=AgentRun)
    g.add_node("model", call_model)
    g.add_node("tools", run_tools)
    g.add_node("answer", answer)
    g.add_node("refused", refused)
    g.add_node("limit", limit)
    g.add_edge(START, "model")
    g.add_conditional_edges("model", after_model, ["tools", "model", "answer", "refused", "limit"])
    g.add_edge("tools", "model")
    for node in ("answer", "refused", "limit"):
        g.add_edge(node, END)
    return g


AGENT = build().compile()


async def run_agent(run: AgentRun, messages: list[BaseMessage]) -> AgentState:
    """Run the loop to the end. Raises what the model or a tool raised; `run.usage` keeps the
    tokens used until then."""
    # Each round is two steps (model, tools) plus the closing step; the graph stops itself at
    # max_calls, so this limit is only a backstop.
    return await AGENT.ainvoke(
        {"messages": messages, "calls": 0}, context=run, config={"recursion_limit": 2 * run.max_calls + 5}
    )
