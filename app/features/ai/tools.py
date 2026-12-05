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

Rules that must always hold are enforced in code by PRE_TOOL_HOOKS, which run before every tool.
They can block a call (raise ToolError) or redirect it (return a result instead of running the
tool), e.g. sending an over-limit refund to a human. Do not rely on the system prompt for these.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.tenancy import tenant_session
from app.features.contacts.models import Contact
from app.features.conversations.models import Conversation, ConversationStatus, Message, SenderType
from app.features.conversations.service import add_message
from app.features.knowledge import service as knowledge
from app.features.knowledge.models import RetrievalSource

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


@dataclass
class ToolContext:
    tenant_id: str
    conversation_id: str
    contact_id: str | None
    handed_off: bool = False
    search_source: str = RetrievalSource.AI  # evaluation runs search as RetrievalSource.EVAL (not logged)
    log: list[dict] = field(default_factory=list)


Handler = Callable[[ToolContext, dict], Awaitable[str]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Handler

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema, "strict": True}


class ToolError(Exception):
    """A tool failure the model receives as structured data, so it can choose how to recover."""

    TRANSIENT = "transient"  # temporary problem; one retry may work
    VALIDATION = "validation"  # bad input; fix the arguments, don't repeat them
    BUSINESS = "business"  # a business rule says no; explain it to the customer
    PERMISSION = "permission"  # a prerequisite is missing or the action is not allowed

    def __init__(self, category: str, message: str, *, retryable: bool = False, customer_message: str | None = None):
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.customer_message = customer_message

    def payload(self) -> str:
        return json.dumps(
            {
                "error_category": self.category,
                "is_retryable": self.retryable,
                "message": str(self),
                "customer_message": self.customer_message,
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
        # Customers only ever get answers from customer-safe and public documents.
        hits = await knowledge.search(
            db, queries, audience="customer", source=ctx.search_source, conversation_id=ctx.conversation_id
        )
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


async def _request_refund(ctx: ToolContext, args: dict) -> str:
    amount = args.get("amount")
    currency = (args.get("currency") or "").strip()
    reason = (args.get("reason") or "").strip()
    reference = (args.get("reference") or "").strip() or None
    if not isinstance(amount, int | float) or isinstance(amount, bool) or amount <= 0:
        raise ToolError(ToolError.VALIDATION, "amount must be a positive number")
    if not _CURRENCY_RE.match(currency):
        raise ToolError(ToolError.VALIDATION, "currency must be a 3-letter code such as AZN, USD or EUR")
    if not reason:
        raise ToolError(ToolError.VALIDATION, "reason must not be empty")
    currency = currency.upper()
    async with tenant_session(ctx.tenant_id) as db:
        conv = await _get_conversation(db, ctx)
        await _note(
            db,
            conv,
            f"Refund request for staff to process: {amount:.2f} {currency}. "
            f"Reference: {reference or '-'}. Reason: {reason}",
            EVENT_REFUND_REQUESTED,
            amount=float(amount),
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
    if name != "request_refund":
        return None
    amount, limit = args.get("amount"), get_settings().ai_refund_auto_limit
    if not isinstance(amount, int | float) or isinstance(amount, bool) or amount <= limit:
        return None  # within the limit, or invalid (the handler reports that)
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


PRE_TOOL_HOOKS: list[PreToolHook] = [require_verified_customer, refund_limit]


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


async def execute_tool(ctx: ToolContext, name: str, args: object) -> tuple[str, bool]:
    """Run a tool through the pre-tool hooks. Returns (result_text, is_error)."""
    entry: dict = {"tool": name, "input": args}
    try:
        tool = TOOLS.get(name)
        if tool is None:
            raise ToolError(ToolError.VALIDATION, f"Unknown tool: {name}")
        if not isinstance(args, dict):
            raise ToolError(ToolError.VALIDATION, "Tool input must be a JSON object")
        for hook in PRE_TOOL_HOOKS:
            redirected = await hook(ctx, name, args)
            if redirected is not None:
                ctx.log.append({**entry, "ok": True, "redirected_by": hook.__name__})
                return redirected, False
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
    return result, False
