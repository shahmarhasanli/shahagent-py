"""Tools the conversation agent can call. Each is scoped to one workspace + conversation.

Handlers open their own short DB session (no session is held open during Claude calls).
Keep tools limited to the current conversation and its contact: the model reads customer
messages and knowledge-base text, either of which may contain prompt-injection attempts.

Add a tool by writing an async handler and registering it in TOOLS. Schemas use
`strict: true`, so every property must be listed in `required` (use a null type for
optional values) and `additionalProperties` must be false.

Failures reach the model as structured JSON (`ToolError.payload`): an `error_category`
(transient | validation | business | permission), `is_retryable`, a message for the model and,
where useful, a `customer_message` it can pass on. A query with no matches is a normal result,
not an error.

Who may use a tool: each Tool lists its `audiences` (customer runs, staff runs) and the
`permissions` a staff member needs. A staff run (a draft) acts as that member (`ToolContext.actor`):
it is offered only the tools they may use, and the `tool_access` hook refuses any other call, so
the rule doesn't depend on what the model sends.

Rules that must always hold are enforced in code by PRE_TOOL_HOOKS, which run before every tool.
They can block a call (raise ToolError) or redirect it (return a result instead of running the
tool), e.g. sending an over-limit refund to staff for approval. Do not rely on the system prompt
for these.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import jsonschema
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.tenancy import tenant_session
from app.features.ai.models import AiToolRule
from app.features.contacts.models import Contact
from app.features.conversations.models import Conversation, ConversationStatus, Message, SenderType
from app.features.conversations.service import add_message
from app.features.knowledge import service as knowledge
from app.features.knowledge.models import RetrievalSource
from app.features.roles.models import ResourceType
from app.features.roles.service import Reader, granted_ids

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CURRENCY_RE = re.compile(r"^[A-Za-z]{3}$")

# Errors worth one quick retry: the database was busy or briefly unreachable.
_TRANSIENT_EXCEPTIONS = (OperationalError, PoolTimeoutError, TimeoutError, ConnectionError)

# Internal-note events (Message.meta["event"]) the tools read back as conversation state.
EVENT_VERIFIED = "customer_verified"
EVENT_VERIFICATION_FAILED = "verification_failed"
EVENT_REFUND_REQUESTED = "refund_requested"
EVENT_HANDOFF = "handoff"
EVENT_REFUND_APPROVAL = "refund_approval"  # a refund above the AI limit waits for staff (meta.run_id)
EVENT_REFUND_DECIDED = "refund_approval_decided"  # staff approved or declined it (meta.run_id, approved)


CUSTOMER = "customer"  # runs answering a customer (widget, channels): nobody's staff rights
STAFF = "staff"  # runs a staff member started (drafts): act as that member


@dataclass(frozen=True)
class Actor:
    """Who a staff run acts for. Taken from the request's TenantContext (a team member) or from a
    workspace API key (app/features/api_keys), never from the conversation or the model. An API key
    has no user: it never reads restricted items or gets restricted tools (access fails closed)."""

    user_id: str | None
    permissions: frozenset[str]
    role_ids: frozenset[str] = frozenset()
    api_key_id: str | None = None

    @classmethod
    def from_ctx(cls, ctx) -> "Actor":
        return cls(user_id=ctx.user.id, permissions=ctx.permissions, role_ids=ctx.role_ids)

    def reader(self) -> Reader:
        return Reader(user_id=self.user_id, role_ids=self.role_ids, can_manage="knowledge.manage" in self.permissions)


@dataclass
class ToolContext:
    tenant_id: str
    conversation_id: str
    contact_id: str | None
    handed_off: bool = False
    search_source: str = RetrievalSource.AI  # evaluation runs search as RetrievalSource.EVAL (not logged)
    log: list[dict] = field(default_factory=list)
    actor: Actor | None = None  # None: a customer run
    allowed: frozenset[str] = frozenset()  # tool names this run may call (set by the agent)
    # Tools from providers (workspace MCP and API tools) offered to this run, by name. Built-in
    # tools are looked up in TOOLS.
    extra: dict[str, "Tool"] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)  # knowledge document id -> title, found by this run
    # The run can pause for staff approval (customer replies). Set by the hook that asks for it.
    approvals: bool = False
    pending_approval: dict | None = None
    run_id: str | None = None  # the AiRun these tool calls belong to (a subagent's parent)
    blocked: frozenset[str] = frozenset()  # tools the workspace's rules keep from the actor
    # Tool results of this run, newest last, cut short. Kept in memory only (never saved or logged):
    # a subagent that stops early hands them to its parent as partial results.
    outputs: list[dict] = field(default_factory=list)

    @property
    def audience(self) -> str:
        return CUSTOMER if self.actor is None else STAFF


Handler = Callable[[ToolContext, dict], Awaitable[str]]


BUILTIN = "builtin"  # Tool.source: defined in this file
SUBAGENT = "subagent"  # Tool.source: a workspace subagent (app/features/subagents)
OUTPUT_KEEP_CHARS = 1500  # of each tool result kept in ToolContext.outputs


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Handler
    audiences: frozenset[str] = frozenset({CUSTOMER})
    permissions: tuple[str, ...] = ()  # all needed by a staff member (staff runs only)
    # Tools a workspace adds (MCP servers, APIs) often have schemas strict mode can't take. Those
    # are sent with strict false, and execute_tool checks their arguments against the schema.
    strict: bool = True
    source: str = BUILTIN  # builtin | mcp | api | subagent
    read_only: bool = True  # false: the tool changes something outside (shown as a warning to staff)
    # Tools that aren't offered on their own while this one is (a subagent's tools are used only
    # through the subagent).
    hides: frozenset[str] = frozenset()

    def usable_by(self, actor: Actor | None) -> bool:
        if actor is None:
            return CUSTOMER in self.audiences
        return STAFF in self.audiences and all(p in actor.permissions for p in self.permissions)

    def definition(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "strict": self.strict,
        }


class ToolError(Exception):
    """A tool failure the model receives as structured data, so it can choose how to recover."""

    TRANSIENT = "transient"  # temporary problem; one retry may work
    VALIDATION = "validation"  # bad input; fix the arguments, don't repeat them
    BUSINESS = "business"  # a business rule says no; explain it to the customer
    PERMISSION = "permission"  # a prerequisite is missing or the action is not allowed

    def __init__(
        self,
        category: str,
        message: str,
        *,
        retryable: bool = False,
        customer_message: str | None = None,
        extra: dict | None = None,
    ):
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.customer_message = customer_message
        self.extra = extra or {}  # more fields for the model (a subagent's partial results)

    def payload(self) -> str:
        return json.dumps(
            {
                "error_category": self.category,
                "is_retryable": self.retryable,
                "message": str(self),
                "customer_message": self.customer_message,
                **self.extra,
            },
            ensure_ascii=False,
        )


def _schema(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


# ---------- shared helpers ----------


async def _events(db: AsyncSession, conversation_id: str) -> list[str]:
    """Events recorded as internal system notes on this conversation, oldest first."""
    metas = await db.scalars(
        select(Message.meta)
        .where(
            Message.conversation_id == conversation_id,
            Message.sender_type == SenderType.system,
            Message.is_internal.is_(True),
        )
        .order_by(Message.created_at)
    )
    return [m.get("event") for m in metas if m and m.get("event")]


async def _note(db: AsyncSession, conv: Conversation, body: str, event: str, **meta) -> None:
    await add_message(
        db, conv, sender_type=SenderType.system, body=body, is_internal=True, meta={"event": event, **meta}
    )


async def _get_conversation(db: AsyncSession, ctx: ToolContext) -> Conversation:
    conv = await db.get(Conversation, ctx.conversation_id)
    if conv is None:
        raise ToolError(ToolError.VALIDATION, "Conversation no longer exists.")
    return conv


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _same_detail(kind: str, given: str, on_file: str) -> bool:
    if kind == "email":
        return given.strip().lower() == on_file.strip().lower()
    a, b = _digits(given), _digits(on_file)
    if not a or not b:
        return False
    # "+994 50 111 22 33" and "050 111 22 33" are the same number: compare the subscriber part.
    return a == b or (len(a) >= 9 and len(b) >= 9 and a[-9:] == b[-9:])


async def _escalate(
    ctx: ToolContext,
    *,
    reason: str,
    customer_request: str | None = None,
    done_so_far: str | None = None,
    recommended_action: str | None = None,
) -> None:
    """Mute the AI, mark the conversation for a human and leave staff a structured summary.

    Staff read this note instead of the whole transcript, so it says what the customer wants,
    what was already done and what to do next.
    """
    async with tenant_session(ctx.tenant_id) as db:
        conv = await _get_conversation(db, ctx)
        verified = EVENT_VERIFIED in await _events(db, conv.id)
        conv.is_ai_muted = True
        conv.status = ConversationStatus.pending_human
        await db.commit()
        lines = ["AI handed this conversation to a human.", f"Reason: {reason}"]
        if customer_request:
            lines.append(f"Customer request: {customer_request}")
        lines.append(f"Customer identity verified: {'yes' if verified else 'no'}")
        if done_so_far:
            lines.append(f"Done so far: {done_so_far}")
        if recommended_action:
            lines.append(f"Recommended action: {recommended_action}")
        await _note(db, conv, "\n".join(lines), EVENT_HANDOFF, reason=reason)
    ctx.handed_off = True


# ---------- handlers ----------


async def _search_knowledge_base(ctx: ToolContext, args: dict) -> str:
    raw = args.get("queries")
    if raw is None and args.get("query"):  # tolerate the older single-query shape
        raw = [args["query"]]
    if not isinstance(raw, list) or not all(isinstance(q, str) for q in raw):
        raise ToolError(ToolError.VALIDATION, "queries must be a list of strings")
    queries = knowledge.clean_queries(raw)
    if not queries:
        raise ToolError(ToolError.VALIDATION, "queries must contain at least one non-empty question")
    async with tenant_session(ctx.tenant_id) as db:
        if ctx.actor is None:
            # Customers only ever get answers from customer-safe and public documents.
            hits = await knowledge.search(
                db, queries, audience="customer", source=ctx.search_source, conversation_id=ctx.conversation_id
            )
        else:
            # A staff run reads what that member may read, internal and restricted documents included.
            hits = await knowledge.search(
                db,
                queries,
                audience="staff",
                source=ctx.search_source,
                conversation_id=ctx.conversation_id,
                reader=ctx.actor.reader(),
            )
    for h in hits:
        ctx.sources.setdefault(h["document_id"], h["document_title"])
    if not hits:
        return "No matching knowledge base entries. Do not guess; say you are not sure or offer a human."
    return json.dumps([_kb_hit(h) for h in hits], ensure_ascii=False)


def _kb_hit(hit: dict) -> dict:
    out = {"source": hit["document_title"], "excerpt": hit["text"]}
    if hit.get("heading_path"):
        out["section"] = hit["heading_path"]
    if hit.get("page_start"):
        start, end = hit["page_start"], hit["page_end"] or hit["page_start"]
        out["pages"] = str(start) if start == end else f"{start}-{end}"
    return out


_HISTORY_CONVERSATIONS = 5
_HISTORY_MESSAGES = 6


async def _get_customer_history(ctx: ToolContext, args: dict) -> str:
    """The customer's earlier conversations in this workspace (staff runs only)."""
    if ctx.contact_id is None:
        return "This conversation has no linked contact, so there is no earlier history."
    async with tenant_session(ctx.tenant_id) as db:
        convs = (
            await db.scalars(
                select(Conversation)
                .where(Conversation.contact_id == ctx.contact_id, Conversation.id != ctx.conversation_id)
                .order_by(Conversation.created_at.desc())
                .limit(_HISTORY_CONVERSATIONS)
            )
        ).all()
        out = []
        for conv in convs:
            messages = (
                await db.scalars(
                    select(Message)
                    .where(
                        Message.conversation_id == conv.id,
                        Message.is_internal.is_(False),
                        Message.sender_type != SenderType.system,
                    )
                    .order_by(Message.created_at.desc())
                    .limit(_HISTORY_MESSAGES)
                )
            ).all()
            out.append(
                {
                    "title": conv.title,
                    "status": conv.status.value,
                    "started": conv.created_at.date().isoformat(),
                    "last_messages": [{"from": m.sender_type.value, "text": m.body[:500]} for m in reversed(messages)],
                }
            )
    if not out:
        return "No earlier conversations with this customer."
    return json.dumps(out, ensure_ascii=False)


async def _update_contact_details(ctx: ToolContext, args: dict) -> str:
    if ctx.contact_id is None:
        raise ToolError(ToolError.BUSINESS, "This conversation has no linked contact.")
    async with tenant_session(ctx.tenant_id) as db:
        contact = await db.get(Contact, ctx.contact_id)
        if contact is None:
            raise ToolError(ToolError.VALIDATION, "The linked contact no longer exists.")
        changed, kept = [], []
        attributes = dict(contact.attributes or {})
        unverified = set(attributes.get("unverified_fields", []))
        for key in ("name", "email", "phone", "language"):
            value = args.get(key)
            if value is None or not str(value).strip():
                continue
            value = str(value).strip()
            if key == "email" and not _EMAIL_RE.match(value):
                raise ToolError(ToolError.VALIDATION, f"'{value}' is not a valid email address")
            current = getattr(contact, key)
            if key in ("email", "phone") and current:
                # Email and phone on file are used to verify identity, so a chat can't replace them.
                if not _same_detail(key, value, current):
                    kept.append(key)
                continue
            setattr(contact, key, value[:320])
            changed.append(key)
            if key in ("email", "phone"):
                unverified.add(key)  # came from the chat, so it can't be used to prove identity
        if changed:
            attributes["unverified_fields"] = sorted(unverified)
            contact.attributes = attributes
            await db.commit()
    parts = [f"Saved: {', '.join(changed)}." if changed else "Nothing new to save."]
    if kept:
        parts.append(
            f"Not changed: {', '.join(kept)}. A different value is already on file and only staff can change it; "
            "tell the customer a team member can update it."
        )
    return " ".join(parts)


async def _verify_customer(ctx: ToolContext, args: dict) -> str:
    s = get_settings()
    email = (args.get("email") or "").strip()
    phone = (args.get("phone") or "").strip()
    if ctx.contact_id is None:
        raise ToolError(
            ToolError.BUSINESS,
            "This conversation has no linked contact, so there is no record to verify against. Hand off to a human.",
            customer_message="I can't confirm your account in this chat, so I'll pass you to a team member.",
        )
    if not email and not phone:
        raise ToolError(ToolError.VALIDATION, "Pass the email and phone number the customer gave you.")

    async with tenant_session(ctx.tenant_id) as db:
        conv = await _get_conversation(db, ctx)
        contact = await db.get(Contact, ctx.contact_id)
        if contact is None:
            raise ToolError(ToolError.VALIDATION, "The linked contact no longer exists.")
        events = await _events(db, conv.id)
        if EVENT_VERIFIED in events:
            return json.dumps({"verified": True, "message": "Already verified in this conversation."})
        failures = events.count(EVENT_VERIFICATION_FAILED)
        if failures >= s.ai_max_verification_attempts:
            raise ToolError(
                ToolError.PERMISSION,
                "Too many failed identity checks in this conversation. Hand off to a human.",
                customer_message="I couldn't confirm your details, so I'll pass you to a team member.",
            )

        untrusted = set((contact.attributes or {}).get("unverified_fields", []))
        on_file = {k: getattr(contact, k) for k in ("email", "phone") if getattr(contact, k) and k not in untrusted}
        if len(on_file) < 2:
            # The web widget links visitors by the email they type, so email alone proves nothing.
            raise ToolError(
                ToolError.BUSINESS,
                "The contact record does not have both an email and a phone number from the business, "
                "so identity cannot be checked in chat. Hand off to a human.",
                customer_message="I can't confirm your account in this chat, so I'll pass you to a team member.",
            )

        given = {"email": email, "phone": phone}
        if all(given[k] and _same_detail(k, given[k], v) for k, v in on_file.items()):
            await _note(
                db, conv, "Customer identity verified: email and phone match the contact record.", EVENT_VERIFIED
            )
            return json.dumps({"verified": True})

        attempts_left = s.ai_max_verification_attempts - failures - 1
        await _note(
            db,
            conv,
            f"Identity check failed ({failures + 1} of {s.ai_max_verification_attempts}).",
            EVENT_VERIFICATION_FAILED,
        )
    return json.dumps(
        {
            "verified": False,
            "attempts_left": attempts_left,
            "message": "The details do not match the record. Do not say which detail was wrong."
            + (" No attempts left: hand off to a human." if attempts_left <= 0 else ""),
        }
    )


def refund_request(args: dict) -> dict:
    """request_refund's input, checked and normalised. Raises ToolError(validation)."""
    amount = args.get("amount")
    currency = str(args.get("currency") or "").strip()
    reason = str(args.get("reason") or "").strip()
    reference = str(args.get("reference") or "").strip() or None
    if not isinstance(amount, int | float) or isinstance(amount, bool) or amount <= 0:
        raise ToolError(ToolError.VALIDATION, "amount must be a positive number")
    if not _CURRENCY_RE.match(currency):
        raise ToolError(ToolError.VALIDATION, "currency must be a 3-letter code such as AZN, USD or EUR")
    if not reason:
        raise ToolError(ToolError.VALIDATION, "reason must not be empty")
    return {"amount": float(amount), "currency": currency.upper(), "reason": reason, "reference": reference}


async def _request_refund(ctx: ToolContext, args: dict) -> str:
    return await file_refund(ctx, refund_request(args))


async def file_refund(ctx: ToolContext, refund: dict, approved_by: str | None = None) -> str:
    """File a checked refund request (`refund_request`) for staff to process. `approved_by`: the team
    member who approved it when it was above the AI limit."""
    amount, currency, reference = refund["amount"], refund["currency"], refund["reference"]
    approval = f" Approved by {approved_by}." if approved_by else ""
    async with tenant_session(ctx.tenant_id) as db:
        conv = await _get_conversation(db, ctx)
        await _note(
            db,
            conv,
            f"Refund request for staff to process: {amount:.2f} {currency}. "
            f"Reference: {reference or '-'}. Reason: {refund['reason']}.{approval}",
            EVENT_REFUND_REQUESTED,
            amount=amount,
            currency=currency,
            reference=reference,
        )
    return json.dumps(
        {
            "status": "submitted",
            "message": "Tell the customer the refund request is filed and a team member will process it. "
            "Do not promise a date.",
        }
    )


async def _remember_fact(ctx: ToolContext, args: dict) -> str:
    fact = (args.get("fact") or "").strip()
    if not fact:
        raise ToolError(ToolError.VALIDATION, "fact must not be empty")
    async with tenant_session(ctx.tenant_id) as db:
        conv = await _get_conversation(db, ctx)
        lines = [line for line in (conv.ai_memory or "").splitlines() if line.strip()]
        lines.append(f"- {fact[:500]}")
        conv.ai_memory = "\n".join(lines[-30:])  # keep the most recent 30 facts
        await db.commit()
    return "Remembered."


async def _handoff_to_human(ctx: ToolContext, args: dict) -> str:
    await _escalate(
        ctx,
        reason=(args.get("reason") or "").strip() or "Customer needs a human agent.",
        customer_request=(args.get("customer_request") or "").strip() or None,
        done_so_far=(args.get("done_so_far") or "").strip() or None,
        recommended_action=(args.get("recommended_action") or "").strip() or None,
    )
    return (
        "Handoff done: a team member will take over and you will not receive further messages. "
        "Tell the customer briefly that a team member will reply soon."
    )


# ---------- pre-tool hooks ----------

# Return None to let the call run, a string to use as the result instead of running the tool,
# or raise ToolError to block it. They run in order, before every tool call.
PreToolHook = Callable[[ToolContext, str, dict], Awaitable[str | None]]

REQUIRES_VERIFIED_CUSTOMER = {"request_refund"}


async def require_verified_customer(ctx: ToolContext, name: str, args: dict) -> str | None:
    if name not in REQUIRES_VERIFIED_CUSTOMER:
        return None
    async with tenant_session(ctx.tenant_id) as db:
        verified = EVENT_VERIFIED in await _events(db, ctx.conversation_id)
    if not verified:
        raise ToolError(
            ToolError.PERMISSION,
            f"{name} needs a verified customer. Ask for their email and phone number, call verify_customer, "
            "then try again.",
        )
    return None


async def refund_limit(ctx: ToolContext, name: str, args: dict) -> str | None:
    """A refund above AI_REFUND_AUTO_LIMIT is never filed by the AI. Where the run can pause
    (customer replies), it waits for a team member with refunds.approve; otherwise the
    conversation goes to a human."""
    if name != "request_refund":
        return None
    amount, limit = args.get("amount"), get_settings().ai_refund_auto_limit
    if not isinstance(amount, int | float) or isinstance(amount, bool) or amount <= limit:
        return None  # within the limit, or invalid (the handler reports that)
    if ctx.approvals:
        ctx.pending_approval = refund_request(args)
        return json.dumps(
            {
                "status": "pending_approval",
                "message": "This refund is above what you may approve, so a team member will review it. Tell the "
                "customer briefly that a colleague is reviewing the refund and you'll reply here once they "
                "decide. Don't promise the outcome or a time.",
            }
        )
    currency = str(args.get("currency") or "").upper()
    await _escalate(
        ctx,
        reason=f"Refund of {amount:.2f} {currency} is above the AI limit of {limit:.2f}.",
        customer_request=str(args.get("reason") or "") or None,
        done_so_far=f"Customer asked for a refund (reference: {args.get('reference') or '-'}). No refund was filed.",
        recommended_action="Review the refund and approve or decline it with the customer.",
    )
    return json.dumps(
        {
            "status": "escalated",
            "message": "This refund is above what you may approve, so a team member now has the case and you will "
            "not receive further messages. Tell the customer briefly that a colleague will review the refund.",
        }
    )


async def tool_access(ctx: ToolContext, name: str, args: dict) -> str | None:
    """A run may only call the tools it was offered: for a staff run, those the member may use."""
    if name not in ctx.allowed:
        who = "this team member" if ctx.actor is not None else "this conversation"
        raise ToolError(ToolError.PERMISSION, f"{name} is not available to {who}.")
    return None


PRE_TOOL_HOOKS: list[PreToolHook] = [tool_access, require_verified_customer, refund_limit]


# ---------- registry ----------

TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        Tool(
            "search_knowledge_base",
            "Search the business's knowledge base (policies, prices, services, FAQs, opening hours, etc.). "
            "Use it before answering any question about the business; never invent business facts. "
            "Pass 1 to 3 phrasings of ONE question in `queries`: the customer's question as a standalone "
            "search (resolve 'it' or 'that' from the conversation), and, when it helps, a rewording with the "
            "terms a business document would use, or the same question in another language the business "
            "may write in (e.g. English and Azerbaijani). Ask about separate topics in separate calls. "
            "Returns excerpts with their source document, section and pages, or a note that nothing relevant "
            "was found.",
            _schema(
                {
                    "queries": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "1 to 3 phrasings of the same question, e.g. "
                        '["rabies vaccine price", "how much does the rabies shot cost"]',
                    }
                }
            ),
            _search_knowledge_base,
            audiences=frozenset({CUSTOMER, STAFF}),
            permissions=("knowledge.read",),
        ),
        Tool(
            "get_customer_history",
            "Look up this customer's earlier conversations with the business (title, status, start date and "
            "the last messages of each). Use it when earlier contact may matter for the reply, e.g. a follow-up "
            "on an order or appointment.",
            _schema({}),
            _get_customer_history,
            audiences=frozenset({STAFF}),
            permissions=("contacts.read", "conversations.read"),
        ),
        Tool(
            "update_contact_details",
            "SAVE details the customer has shared about themselves (name, email, phone, language) so staff can "
            "reach them later. Pass null for anything not provided. It only fills in missing details: an email or "
            "phone already on file is never replaced. Do NOT use it to check who the customer is; use "
            "verify_customer for that.",
            _schema(
                {
                    "name": {"type": ["string", "null"]},
                    "email": {"type": ["string", "null"]},
                    "phone": {"type": ["string", "null"]},
                    "language": {"type": ["string", "null"], "description": "ISO 639-1 code, e.g. 'en', 'az'"},
                }
            ),
            _update_contact_details,
        ),
        Tool(
            "verify_customer",
            "CHECK that the customer is the account holder by comparing the email AND phone number they give you "
            "with the contact record. Saves nothing. Required before request_refund. Ask the customer for both "
            "details; never read them out or hint at them. Returns {verified: true} or {verified: false, "
            "attempts_left}. To store new details instead, use update_contact_details.",
            _schema(
                {
                    "email": {"type": ["string", "null"], "description": "Email the customer typed in this chat"},
                    "phone": {
                        "type": ["string", "null"],
                        "description": "Phone number the customer typed in this chat",
                    },
                }
            ),
            _verify_customer,
        ),
        Tool(
            "request_refund",
            "File a refund request for staff to process, after verify_customer has succeeded. Use only when the "
            "customer asks for money back and the knowledge base says the case qualifies. Large amounts are sent "
            "to a human automatically. Returns {status: 'submitted'} or {status: 'escalated'}.",
            _schema(
                {
                    "amount": {"type": "number", "description": "Amount to refund, e.g. 40"},
                    "currency": {"type": "string", "description": "3-letter code, e.g. 'AZN'"},
                    "reference": {
                        "type": ["string", "null"],
                        "description": "Invoice, order or appointment reference the customer gave, if any",
                    },
                    "reason": {"type": "string", "description": "One sentence: why the customer wants the refund"},
                }
            ),
            _request_refund,
        ),
        Tool(
            "remember_fact",
            "Store a short fact about this customer or their request that will matter later in this conversation "
            "(e.g. their order number, preferred date). Not for things already in the chat history.",
            _schema({"fact": {"type": "string"}}),
            _remember_fact,
        ),
        Tool(
            "handoff_to_human",
            "Hand the conversation to a human team member. Use when the customer asks for a person, when a policy "
            "does not cover their request, or when you cannot make progress. Staff will not read the whole chat, "
            "so fill in the summary fields.",
            _schema(
                {
                    "reason": {"type": "string", "description": "One sentence for staff: why a human is needed"},
                    "customer_request": {"type": ["string", "null"], "description": "What the customer wants"},
                    "done_so_far": {"type": ["string", "null"], "description": "What you already checked or did"},
                    "recommended_action": {"type": ["string", "null"], "description": "What staff should do next"},
                }
            ),
            _handoff_to_human,
        ),
    ]
}


async def _run_handler(tool: Tool, ctx: ToolContext, args: dict) -> str:
    """Run a handler, retrying once on a transient database error before reporting it."""
    try:
        return await tool.handler(ctx, args)
    except _TRANSIENT_EXCEPTIONS as e:
        logger.warning("Transient error in tool %s, retrying once: %s", tool.name, e)
    try:
        return await tool.handler(ctx, args)
    except _TRANSIENT_EXCEPTIONS as e:
        raise ToolError(
            ToolError.TRANSIENT,
            "Temporary problem reaching our records. You may try once more; if it fails again, hand off to a human.",
            retryable=True,
        ) from e


# ---------- tools from other modules ----------

# A provider returns the tools a workspace added (its published MCP and API tools), as Tool
# objects whose `audiences` are the use cases they are enabled for. It is called with a session
# bound to the workspace, inside the run's short prepare session, so no session stays open while
# the model works; each handler opens what it needs. Modules register one at import time, so this
# module never imports them.
ToolProvider = Callable[[AsyncSession], Awaitable[list[Tool]]]
_PROVIDERS: list[ToolProvider] = []


def register_tool_provider(provider: ToolProvider) -> None:
    if provider not in _PROVIDERS:
        _PROVIDERS.append(provider)


async def provided_tools(db: AsyncSession) -> list[Tool]:
    """The workspace's tools from every provider. A name taken by a built-in tool or an earlier
    provider is skipped, so a workspace tool can never stand in for a built-in one."""
    seen = set(TOOLS)
    out: list[Tool] = []
    for provider in _PROVIDERS:
        for tool in await provider(db):
            if tool.name in seen:
                logger.warning("Skipped provided tool %s: the name is already taken", tool.name)
                continue
            seen.add(tool.name)
            out.append(tool)
    return out


async def all_tools(db: AsyncSession) -> dict[str, Tool]:
    """Built-in tools and the workspace's provided tools, by name."""
    return {**TOOLS, **{t.name: t for t in await provided_tools(db)}}


# Names of a workspace's own tools, published or not, so a new tool never takes one (MCP and API
# tools live in different modules, and both register here).
ToolNames = Callable[[AsyncSession], Awaitable[set[str]]]
_NAME_SOURCES: list[ToolNames] = []
TOOL_NAME_MAX = 36  # access rules store the name in access_grants.resource_id
_NAME_UNSAFE = re.compile(r"[^a-zA-Z0-9_-]+")


def register_tool_names(source: ToolNames) -> None:
    if source not in _NAME_SOURCES:
        _NAME_SOURCES.append(source)


async def taken_tool_names(db: AsyncSession) -> set[str]:
    """Built-in tool names and every workspace tool's name."""
    taken = set(TOOLS)
    for source in _NAME_SOURCES:
        taken |= await source(db)
    return taken


def slugify(value: str, limit: int = 20, fallback: str = "tool") -> str:
    """Lowercase letters, digits, _ and -, at most `limit` characters."""
    slug = _NAME_UNSAFE.sub("_", value.strip().lower()).strip("_-")
    return slug[:limit].strip("_-") or fallback


def unique_tool_name(prefix: str, name: str, taken: set[str]) -> str:
    """`<prefix>_<name>` as a tool name: at most TOOL_NAME_MAX characters, not in `taken` (pass
    `taken_tool_names`) and never a built-in tool's name."""
    base = f"{prefix}_{_NAME_UNSAFE.sub('_', name).strip('_-') or 'tool'}"[:TOOL_NAME_MAX].rstrip("_-")
    candidate, n = base, 2
    while candidate in taken or candidate in TOOLS:
        suffix = f"_{n}"
        candidate, n = base[: TOOL_NAME_MAX - len(suffix)] + suffix, n + 1
    return candidate


def strict_compatible(schema: object) -> bool:
    """Whether strict tool use can take this schema as it is: every object lists all its properties
    in `required` and sets additionalProperties false, and nothing strict mode rejects is used."""
    if not isinstance(schema, dict):
        return True
    if any(k in schema for k in ("$ref", "oneOf", "allOf", "not", "if", "patternProperties")):
        return False
    if schema.get("type") == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        if schema.get("additionalProperties") is not False or set(schema.get("required") or []) != set(props):
            return False
        if not all(strict_compatible(v) for v in props.values()):
            return False
    if "items" in schema and not strict_compatible(schema["items"]):
        return False
    return all(strict_compatible(v) for v in schema.get("anyOf") or [])


def tools_for(
    actor: Actor | None,
    names: tuple[str, ...] | None = None,
    blocked: frozenset[str] = frozenset(),
    extra: list[Tool] = (),
) -> list[Tool]:
    """The tools a run may use: customer tools, or the staff tools the member holds the permissions
    for, minus `blocked` (the workspace's tool rules). `extra`: the workspace's provided tools
    (`provided_tools`). `names` narrows it further (evaluations use the knowledge tool only). A tool
    another offered tool `hides` is left out."""
    candidates = [*TOOLS.values(), *(t for t in extra if t.name not in TOOLS)]
    offered = [
        t for t in candidates if t.usable_by(actor) and t.name not in blocked and (names is None or t.name in names)
    ]
    hidden = frozenset().union(*(t.hides for t in offered))
    return [t for t in offered if t.name not in hidden]


async def blocked_by_rules(db: AsyncSession, actor: Actor) -> frozenset[str]:
    """Staff tools the workspace restricted and didn't open to this member (by name or through an
    active custom role). Holders of ai.manage are never blocked. Customer runs have no member, so
    rules don't apply to them."""
    if "ai.manage" in actor.permissions:
        return frozenset()
    restricted = list((await db.scalars(select(AiToolRule.tool_name).where(AiToolRule.restricted.is_(True)))).all())
    if not restricted:
        return frozenset()
    reader = Reader(user_id=actor.user_id, role_ids=actor.role_ids)
    return frozenset(restricted) - await granted_ids(db, ResourceType.AI_TOOL, restricted, reader)


def _check_arguments(tool: Tool, args: dict) -> None:
    """Arguments of a non-strict tool, checked against its schema before it runs."""
    try:
        jsonschema.validate(args, tool.input_schema)
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "input"
        raise ToolError(ToolError.VALIDATION, f"Invalid arguments ({where}): {e.message}") from None
    except jsonschema.SchemaError:
        raise ToolError(ToolError.BUSINESS, "This tool's input schema is invalid; staff need to fix it.") from None


async def execute_tool(ctx: ToolContext, name: str, args: object) -> tuple[str, bool]:
    """Run a tool through the pre-tool hooks. Returns (result_text, is_error)."""
    entry: dict = {"tool": name, "input": args}
    try:
        tool = TOOLS.get(name) or ctx.extra.get(name)
        if tool is None:
            raise ToolError(ToolError.VALIDATION, f"Unknown tool: {name}")
        if not isinstance(args, dict):
            raise ToolError(ToolError.VALIDATION, "Tool input must be a JSON object")
        for hook in PRE_TOOL_HOOKS:
            redirected = await hook(ctx, name, args)
            if redirected is not None:
                ctx.log.append({**entry, "ok": True, "redirected_by": hook.__name__})
                return redirected, False
        if not tool.strict:
            _check_arguments(tool, args)
        result = await _run_handler(tool, ctx, args)
    except _TRANSIENT_EXCEPTIONS:  # a hook could not reach the database
        logger.warning("Transient error before tool %s", name, exc_info=True)
        err = ToolError(
            ToolError.TRANSIENT, "Temporary problem reaching our records. You may try once more.", retryable=True
        )
        ctx.log.append({**entry, "ok": False, "error_category": err.category, "error": str(err)})
        return err.payload(), True
    except ToolError as e:
        ctx.log.append({**entry, "ok": False, "error_category": e.category, "error": str(e)})
        return e.payload(), True
    ctx.log.append({**entry, "ok": True})
    ctx.outputs.append({"tool": name, "result": result[:OUTPUT_KEEP_CHARS]})
    return result, False
