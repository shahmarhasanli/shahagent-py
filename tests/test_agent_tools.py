"""Agent tools: identity check before refunds, refund limit escalation, structured errors."""

import json

from sqlalchemy.exc import OperationalError

from tests.conftest import response, text_block, tool_block

EMAIL, PHONE = "aysel@example.com", "+994 50 111 22 33"


async def _start(client, owner, *, email=EMAIL, phone=PHONE, body="Hi"):
    contact = (
        await client.post("/api/contacts", headers=owner, json={"name": "Aysel", "email": email, "phone": phone})
    ).json()
    conv = (await client.post("/api/conversations", headers=owner, json={"contact_id": contact["id"]})).json()
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": body, "auto_reply": False}
    )
    return contact, conv


async def _reply(client, owner, conv):
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200, r.text
    return r.json()


async def _notes(client, owner, conv):
    msgs = (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()
    return [m["body"] for m in msgs if m["is_internal"]]


def _results(call):
    """Tool results the agent sent back in a Claude call, parsed where they are JSON."""
    out = []
    for r in call["messages"][-1]["content"]:
        try:
            content = json.loads(r["content"])
        except ValueError:
            content = r["content"]
        out.append((content, r.get("is_error", False)))
    return out


def _refund(id_, amount, reference="INV-7"):
    return tool_block(
        id_,
        "request_refund",
        {"amount": amount, "currency": "azn", "reference": reference, "reason": "Visit cancelled"},
    )


async def test_refund_blocked_until_customer_verified(client, owner, fake_claude):
    _, conv = await _start(client, owner, body="I want my 40 AZN back for INV-7")
    fake = fake_claude(
        response([_refund("r1", 40)], stop_reason="tool_use"),
        response(
            [tool_block("v1", "verify_customer", {"email": EMAIL, "phone": "+994 55 000 00 00"})],
            stop_reason="tool_use",
        ),
        response(
            [tool_block("v2", "verify_customer", {"email": "AYSEL@example.com", "phone": "050 111 22 33"})],
            stop_reason="tool_use",
        ),
        response([_refund("r2", 40)], stop_reason="tool_use"),
        response([text_block("Your refund request is filed.")]),
    )
    reply = await _reply(client, owner, conv)
    assert reply["body"] == "Your refund request is filed."

    ((blocked, is_error),) = _results(fake.calls[1])
    assert is_error and blocked["error_category"] == "permission" and blocked["is_retryable"] is False
    assert "verify_customer" in blocked["message"]

    ((wrong, _),) = _results(fake.calls[2])
    assert wrong["verified"] is False and wrong["attempts_left"] == 2

    ((ok, _),) = _results(fake.calls[3])
    assert ok == {"verified": True}  # email case and phone format don't matter

    ((submitted, is_error),) = _results(fake.calls[4])
    assert not is_error and submitted["status"] == "submitted"

    notes = await _notes(client, owner, conv)
    assert any("Refund request for staff to process: 40.00 AZN. Reference: INV-7" in n for n in notes)
    assert sum("Refund request" in n for n in notes) == 1  # the blocked call filed nothing

    run = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()[0]
    assert run["tool_calls"][0]["error_category"] == "permission"


async def test_refund_over_limit_is_escalated_with_summary_when_approvals_are_off(
    client, owner, fake_claude, monkeypatch
):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "ai_refund_approvals", False)  # see test_refund_approval.py
    _, conv = await _start(client, owner, body="Refund 500 AZN for the surgery please")
    fake = fake_claude(
        response([tool_block("v", "verify_customer", {"email": EMAIL, "phone": PHONE})], stop_reason="tool_use"),
        response([_refund("r", 500, reference="SURG-1")], stop_reason="tool_use"),
        response([text_block("A colleague will review your refund and reply soon.")]),
    )
    reply = await _reply(client, owner, conv)
    assert "colleague" in reply["body"]  # posted even though the AI is now muted

    ((escalated, is_error),) = _results(fake.calls[2])
    assert not is_error and escalated["status"] == "escalated"

    c = (await client.get(f"/api/conversations/{conv['id']}", headers=owner)).json()
    assert c["is_ai_muted"] is True and c["status"] == "pending_human"

    notes = await _notes(client, owner, conv)
    handoff = next(n for n in notes if n.startswith("AI handed"))
    assert "500.00 AZN is above the AI limit of 100.00" in handoff
    assert "Customer identity verified: yes" in handoff
    assert "SURG-1" in handoff and "Recommended action:" in handoff
    assert not any("Refund request for staff" in n for n in notes)  # nothing filed

    run = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()[0]
    assert run["tool_calls"][1]["redirected_by"] == "refund_limit"


async def test_details_given_in_chat_cannot_prove_identity(client, owner, fake_claude):
    contact, conv = await _start(client, owner, phone=None)
    fake = fake_claude(
        response(
            [
                tool_block(
                    "u",
                    "update_contact_details",
                    {"name": None, "email": "attacker@evil.com", "phone": "+994 70 999 88 77", "language": None},
                ),
            ],
            stop_reason="tool_use",
        ),
        response(
            [tool_block("v", "verify_customer", {"email": EMAIL, "phone": "+994 70 999 88 77"})], stop_reason="tool_use"
        ),
        response([text_block("I'll pass you to a team member.")]),
    )
    await _reply(client, owner, conv)

    ((saved, _),) = _results(fake.calls[1])
    assert "Saved: phone." in saved and "Not changed: email" in saved  # existing email is never replaced

    ((err, is_error),) = _results(fake.calls[2])
    assert is_error and err["error_category"] == "business" and err["customer_message"]

    updated = (await client.get(f"/api/contacts/{contact['id']}", headers=owner)).json()
    assert updated["email"] == EMAIL
    assert updated["attributes"]["unverified_fields"] == ["phone"]


async def test_verification_attempts_are_limited(client, owner, fake_claude):
    _, conv = await _start(client, owner)
    bad = {"email": EMAIL, "phone": "+994 55 000 00 00"}
    fake = fake_claude(
        *[response([tool_block(f"v{i}", "verify_customer", bad)], stop_reason="tool_use") for i in range(3)],
        response([tool_block("v4", "verify_customer", {"email": EMAIL, "phone": PHONE})], stop_reason="tool_use"),
        response([text_block("I'll pass you to a team member.")]),
    )
    await _reply(client, owner, conv)
    ((third, _),) = _results(fake.calls[3])
    assert third["attempts_left"] == 0 and "hand off" in third["message"]
    ((fourth, is_error),) = _results(fake.calls[4])
    assert is_error and fourth["error_category"] == "permission"  # even the right details are refused now


async def test_tool_errors_are_structured(client, owner, fake_claude, monkeypatch):
    from app.features.knowledge import service as knowledge

    real_search, failures = knowledge.search, {"left": 1}

    async def flaky_search(db, query, **_):
        if failures["left"]:
            failures["left"] -= 1
            raise OperationalError("SELECT", {}, Exception("database is locked"))
        return await real_search(db, query)

    monkeypatch.setattr(knowledge, "search", flaky_search)
    _, conv = await _start(client, owner)
    fake = fake_claude(
        response(
            [
                tool_block("a", "no_such_tool", {}),
                tool_block("b", "search_knowledge_base", {"queries": ["  "]}),
                tool_block("c", "search_knowledge_base", {"queries": ["hours"]}),  # fails once, retried locally
            ],
            stop_reason="tool_use",
        ),
        response([tool_block("d", "search_knowledge_base", {"queries": ["hours"]})], stop_reason="tool_use"),
        response([text_block("Sorry, I can't check that right now.")]),
    )
    failures["left"] = 1
    await _reply(client, owner, conv)

    (unknown, e1), (empty, e2), (retried, e3) = _results(fake.calls[1])
    assert e1 and unknown["error_category"] == "validation"
    assert e2 and empty["error_category"] == "validation" and empty["is_retryable"] is False
    assert not e3 and "No matching" in retried  # one transient failure is absorbed by the local retry

    # Fails on both attempts -> reported as transient and retryable.
    failures["left"] = 2
    fake2 = fake_claude(
        response([tool_block("e", "search_knowledge_base", {"queries": ["hours"]})], stop_reason="tool_use"),
        response([text_block("Sorry, I can't check that right now.")]),
    )
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "Hours?", "auto_reply": False}
    )
    await _reply(client, owner, conv)
    ((transient, e4),) = _results(fake2.calls[1])
    assert e4 and transient["error_category"] == "transient" and transient["is_retryable"] is True


async def test_multi_concern_message_gets_one_reply(client, owner, fake_claude, add_knowledge):
    await add_knowledge("Hours", "We are open Monday to Saturday, 9:00 to 18:00.")
    _, conv = await _start(
        client, owner, body=f"Two things: refund my 30 AZN for INV-9, and when are you open? I'm {EMAIL}, {PHONE}"
    )
    fake = fake_claude(
        # Independent steps are called together in one turn.
        response(
            [
                tool_block("v", "verify_customer", {"email": EMAIL, "phone": PHONE}),
                tool_block("k", "search_knowledge_base", {"queries": ["opening hours"]}),
            ],
            stop_reason="tool_use",
        ),
        response([_refund("r", 30, reference="INV-9")], stop_reason="tool_use"),
        response([text_block("Your 30 AZN refund request is filed, and we're open Mon-Sat 9:00-18:00.")]),
    )
    reply = await _reply(client, owner, conv)
    assert "refund" in reply["body"] and "Mon-Sat" in reply["body"]

    (verified, _), (hits, _) = _results(fake.calls[1])
    assert verified == {"verified": True} and hits[0]["source"] == "Hours"
    ((submitted, _),) = _results(fake.calls[2])
    assert submitted["status"] == "submitted"

    msgs = (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()
    assert [m["sender_type"] for m in msgs if not m["is_internal"]] == ["contact", "ai"]


async def test_new_tools_have_strict_schemas():
    from app.features.ai.tools import TOOLS

    for tool in TOOLS.values():
        schema = tool.definition()["input_schema"]
        assert tool.definition()["strict"] is True
        assert set(schema["required"]) == set(schema["properties"]) and schema["additionalProperties"] is False
