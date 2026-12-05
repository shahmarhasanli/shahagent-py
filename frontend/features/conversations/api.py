from core import api


def list_conversations(status: str | None = None, limit: int = 100) -> list[dict]:
    params = {"limit": limit, **({"status": status} if status else {})}
    return api.get("/conversations", params=params)


def create_conversation(title: str | None) -> dict:
    return api.post("/conversations", json={"title": title})


def get_conversation(conversation_id: str) -> dict:
    return api.get(f"/conversations/{conversation_id}")


def update_conversation(conversation_id: str, **changes) -> dict:
    return api.patch(f"/conversations/{conversation_id}", json=changes)


def list_messages(conversation_id: str, limit: int = 200) -> list[dict]:
    return api.get(f"/conversations/{conversation_id}/messages", params={"limit": limit})


def send_staff_message(conversation_id: str, body: str, internal: bool) -> dict:
    return api.post(f"/conversations/{conversation_id}/messages", json={"body": body, "is_internal": internal})


def ingest_customer_message(conversation_id: str, body: str, auto_reply: bool) -> dict:
    return api.post(f"/conversations/{conversation_id}/inbound", json={"body": body, "auto_reply": auto_reply})


def ai_draft(conversation_id: str, instruction: str | None) -> dict:
    return api.post(f"/ai/conversations/{conversation_id}/draft", json={"instruction": instruction or None})


def ai_reply_now(conversation_id: str) -> dict | None:
    return api.post(f"/ai/conversations/{conversation_id}/reply")


def decide_refund(run_id: str, approve: bool, note: str | None) -> dict:
    return api.post(f"/ai/runs/{run_id}/approval", json={"approve": approve, "note": note or None})


def list_ai_runs(conversation_id: str) -> list[dict]:
    return api.get(f"/ai/conversations/{conversation_id}/runs")
