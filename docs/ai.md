# The AI agent

How the agent answers, which models it can use, what waits for a person, and what it costs.

## How the agent works

When a customer message arrives, a background task runs `agent.respond`:

- It skips the reply if AI is disabled for the workspace, muted for the conversation, the
  latest customer message already has a reply, or a monthly AI limit is reached.
  A per-conversation lock stops double replies.
- It holds no database connection while the model is generating: it reads what it needs in one
  short session, each tool opens its own, and the result is saved in another. If staff take over
  during generation, the AI's reply is discarded.
- It maps history to model turns. Staff messages are labelled `[Staff]`. Internal notes and
  system messages are never sent to the model.
- The loop is a LangGraph graph (`app/features/ai/graph.py`): model → tools → model until the
  model answers, refuses or reaches `AI_MAX_TOOL_ITERATIONS`. Tools run through `execute_tool`, so
  the pre-tool hooks apply to every call. With Claude it uses strict tool schemas, `effort`,
  prompt caching and server-side refusal fallback; other providers get what they support (below).
- It saves the reply, pushes it over SSE to the widget and the inbox, and records an `AiRun`
  with provider, model, tokens, cost, duration, timed steps, tool calls and errors
  (`GET /api/ai/conversations/{id}/runs`).
- If the model refuses, the conversation goes to a human instead of leaving the customer with no
  reply.

## Model providers

Every model call (agent, drafts, eval judge, contextual retrieval, scanned pages) goes through
`app/features/ai/llm.py`, built on LangChain. Claude is the default and always available. OpenAI,
DeepSeek and Gemini are offered when their package is installed and their key is set:

```powershell
uv sync --group providers      # langchain-openai, langchain-deepseek, langchain-google-genai
```

Set `OPENAI_API_KEY`, `DEEPSEEK_API_KEY` and/or `GOOGLE_API_KEY` in `.env`. `AI_PROVIDER` (default
`anthropic`) is the server default. A workspace picks its own with `PATCH /api/ai/settings
{"provider": "openai", "model": "..."}` (a model is required for a non-default provider; 422 when
the provider isn't available here). `GET /api/ai/settings` lists the available `providers`; the AI
page has a picker. The token limit weights cached tokens the way each provider bills them (below).

| | Claude | OpenAI | DeepSeek | Gemini |
|---|---|---|---|---|
| Effort | ✓ | ✓ (reasoning effort) | | ✓ (thinking level) |
| Strict tool schemas | ✓ | ✓ | | converted (`anyOf` nullables) |
| Prompt caching | explicit | automatic | automatic | implicit |
| Refusal fallback | ✓ | | | |
| Scanned PDF pages | ✓ | ✓ | skipped, `error` says why | ✓ |
| Eval judge (structured output) | ✓ | ✓ | | ✓ |
| Context batches (half price) | ✓ | live calls | live calls | live calls |

LangSmith tracing stays off unless `LANGSMITH_TRACING_ENABLED=true`, because it sends
conversations to an outside service.

## Refund approval

A refund above `AI_REFUND_AUTO_LIMIT` waits for a team member instead of going to a human:

1. The AI writes a holding reply in the customer's language, and the graph pauses with
   LangGraph's `interrupt()`. The run is `awaiting_approval`, and the inbox shows an Approve /
   Decline card (an internal note with `meta.event = refund_approval`).
2. `POST /api/ai/runs/{run_id}/approval {"approve": true, "note": "..."}` (needs `refunds.approve`)
   resumes the run: an approved refund is filed, and the AI tells the customer either way. A second
   decision gets 409; another workspace's run 404.
3. After `AI_APPROVAL_TTL_HOURS` (48) the approval expires: the maintenance worker (every
   `AI_MAINTENANCE_INTERVAL_SECONDS`, 900) hands the conversation to a human and closes the card. A
   decision attempt after that, or before the worker gets to it, gets 409 and does the same.

The paused state is saved in two tenant-owned tables (`app/features/ai/checkpoints.py`) and deleted
once the run finishes. A resumed run continues from where it paused, so it doesn't see customer
messages sent while it waited. `AI_REFUND_APPROVALS=false` restores the old handoff.

To add a tool, write a handler in `app/features/ai/tools.py` and register it in `TOOLS`
with its `audiences` (`customer`, `staff`) and, for staff runs, the `permissions` a team member
needs (the `add-ai-tool` Claude skill walks through it).

## Tool errors, identity checks and refunds

- Tool failures go back to Claude as JSON: `error_category` (`transient`, `validation`,
  `business`, `permission`), `is_retryable`, a message and an optional `customer_message`.
  A transient database error is retried once inside the tool before it is reported.
- `PRE_TOOL_HOOKS` run before every tool call and enforce rules in code, not in the prompt:
  - `require_verified_customer`: `request_refund` is blocked until `verify_customer` has passed in
    this conversation.
  - `refund_limit`: refunds above `AI_REFUND_AUTO_LIMIT` (default 100) are not filed by the AI.
    They wait for staff approval (above), or with `AI_REFUND_APPROVALS=false` the conversation goes
    to a human with a structured note (reason, request, verified or not, next step).
- `verify_customer` needs both the email and the phone on file to match. Email alone isn't enough,
  because the widget links visitors to a contact by the email they type. Details the AI saved from
  the chat are marked `unverified_fields` on the contact and never count, and the AI can't replace
  an email or phone already on file. After `AI_MAX_VERIFICATION_ATTEMPTS` (default 3) failures,
  the check is refused.
- Verification, failed checks, refund requests and handoffs are stored as internal notes with
  `meta.event`, so staff see them in the inbox and they carry over between replies.

## Drafting with AI (staff)

`POST /api/ai/conversations/{id}/draft` (needs `ai.draft` and `conversations.read`, body
`{"instruction": "offer Saturday at 10:00"}`, optional) has Claude write the next message for the
team member to edit and send. In the staff app: "✨ Draft with AI" above the reply box.

- The draft **acts as the team member**. It is offered only the staff tools they hold the
  permissions for (today `search_knowledge_base` with `knowledge.read`, and `get_customer_history`
  with `contacts.read` + `conversations.read`). The `tool_access` pre-tool hook refuses anything
  else, so a model that calls another tool gets a permission error.
- Knowledge search reads what that member may read, staff-only and restricted documents included.
  The response lists the documents used with their visibility, and the staff app warns when a
  staff-only one was used.
- Nothing is posted. The run is recorded with purpose `draft` and `acting_user_id`, and counts
  against the monthly limits (409 naming the limit once one is reached).
- Customer replies are unchanged: no team member is behind them, so they get the customer tools
  only.

## AI tool access

`PUT /api/ai/tools/{name}/access` (needs `ai.manage`) limits a staff tool to chosen custom roles
and/or members, with `{"restricted": true, "role_ids": [...], "user_ids": [...]}`. `GET /api/ai/tools`
lists every tool with who it is for, the permissions it needs, its rule, its `source` (`builtin`,
`mcp`, `api`) and whether it only reads (`read_only`). In the staff app: Tools page, "Built-in" tab.

## AI usage, cost and limits

Every AI call is stored as an `AiRun`: reply, draft, subagent call, workflow step, scanned-page reading,
contextual retrieval or quality check.

- **Tokens.** Raw counts (input, output, cache reads, cache writes) plus `billed_tokens`: output plus
  input weighted the way the provider bills cache reads and writes (Claude: reads 0.1×, writes 1.25×,
  or 2× for the 1-hour cache; OpenAI and DeepSeek: reads 0.1×; Gemini: reads 0.25×), halved for
  batches. The token limit counts `billed_tokens` (migration 0015 set old runs to input + output).
- **Cost.** `AI_MODEL_PRICES` is JSON in `.env`, USD per million tokens per `provider:model`:
  `{"anthropic:claude-opus-5-5": {"input": 5, "output": 25}, "voyage:voyage-4": {"input": 0.06}}`.
  `cache_read` and `cache_write` prices are optional (the cache weights apply to the input price).
  No prices are built in. A model without a price has no cost and is listed in `unpriced_models`.
- **Limits.** Each workspace has a monthly token limit (`AI_DEFAULT_MONTHLY_TOKEN_LIMIT`) and can set
  a USD limit (`monthly_cost_limit_usd`, default `AI_DEFAULT_MONTHLY_COST_LIMIT_USD`, none). Whichever
  is reached first stops replies, drafts, scanned pages, contexts and quality checks. A USD limit
  needs a price for the workspace's model (422 otherwise).
- **`GET /api/ai/usage`** returns the totals, `limited_by`, `near_limit` (80% of a limit), and this
  month `by_purpose`, `by_model` and `daily`. The AI page shows them with a chart and a banner.
- **Timing.** Each run stores `duration_ms`, `model_calls`, `finish` (the last finish reason) and
  `steps`: every model call (time, finish, tokens), tool (time, ok, error category) and approval
  wait. The inbox run log shows them. After `AI_RUN_DETAIL_DAYS` (90) the maintenance worker clears
  steps and tool details; totals stay.
