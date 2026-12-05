---
name: add-ai-tool
description: Give the shahagent-py customer-facing AI agent a new tool (look something up, take an action, hand off), with a strict schema, code-enforced guards and fake-Claude tests. Use for "let the AI book appointments", "the bot should check order status", or any new agent capability.
---

# Add a tool to the AI agent

All tools live in `app/features/ai/tools.py` and run through `execute_tool`. The conventions are
in the workspace rule `../.claude/rules/ai-tools.md`; the steps below apply them.

## 1. Design it

- One clear job per tool. Write down: what it does, the input (with an example), what it
  returns, and which existing tool the model might confuse it with.
- Decide the guards that must always hold (identity verified, amount limits, opening hours).
  Those go in code as a pre-tool hook, never only in the prompt.
- Reads and writes go through the module that owns the data: call its `service.py`, don't
  duplicate queries. If the module has no service function yet, add one there.

## 2. Handler

```python
async def _<name>(ctx: ToolContext, args: dict) -> str:
    async with tenant_session(ctx.tenant_id) as db:   # its own short session
        ...
    return json.dumps({...})   # or a short plain-text result
```

- Open a new session inside the handler. Never hold one across the Claude call.
- Raise `ToolError(ToolError.VALIDATION | BUSINESS | PERMISSION | TRANSIENT, message,
  customer_message=..., retryable=...)` for failures. "Nothing found" is a normal result, not an error.
- Record anything staff should see as an internal note with `meta.event` (see `_note`).

## 3. Register it

Add a `Tool(name, description, _schema({...}), _<name>)` to `TOOLS`:
- `_schema` makes it strict: every property is required; use `["string", "null"]` for values
  that may be missing.
- The description says what it does, the input with an example, what it returns, and when to
  use a similar tool instead.
- `audiences=frozenset({CUSTOMER})` (the default), `{STAFF}` or both: customer replies, staff drafts
  (which act as the team member), or both.
- For a staff tool, `permissions=("module.read", ...)`: the permission codes the API already uses
  for the same data or action (`app/features/roles/service.py` `PERMISSIONS`). Add a catalog entry
  (with EN + AZ labels in `frontend/features/roles/strings.py`) if none fits. A staff run with a
  `ctx.actor` must only read or change what that member could through the API.
- Keep the name within 36 characters (it is the access-grant id for tool rules).

If it needs a guard, write `async def <guard>(ctx, name, args) -> str | None` (return a message
to block and redirect, `None` to allow) and add it to `PRE_TOOL_HOOKS`.

If the action needs a staff decision first (like refunds above `AI_REFUND_AUTO_LIMIT`), don't
block in the tool: have the guard set `ctx.pending_approval`, and let the graph's approval node
pause with `interrupt()` (`app/features/ai/graph.py`) and do the action on resume.

The schema is written once; `app/features/ai/llm.py` adapts it to each provider (OpenAI,
DeepSeek, Gemini), so don't write provider-specific variants.

## 4. Test with fake Claude

In `tests/test_agent_tools.py` use `fake_claude` and script turns with `response(...)` and
`tool_block(...)`:
- the model calls the tool → the right data comes back and the reply is saved,
- the guard blocks the call when its rule isn't met,
- the error path returns structured JSON with `error_category` and `is_retryable`,
- a second workspace's data never shows up in the result.

No real Claude calls in tests. `fake_claude` sits under LangChain (it replaces the Anthropic
client `llm.get_client` returns), so the real request building and reply parsing run.

## 5. Check

```powershell
uv run ruff check .
uv run pytest
```
