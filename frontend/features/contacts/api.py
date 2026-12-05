from core import api


def list_contacts(q: str | None = None, limit: int = 200) -> list[dict]:
    return api.get("/contacts", params={"limit": limit, **({"q": q} if q else {})})


def create_contact(body: dict) -> dict:
    return api.post("/contacts", json=body)


def update_contact(contact_id: str, body: dict) -> dict:
    return api.patch(f"/contacts/{contact_id}", json=body)


def delete_contact(contact_id: str) -> None:
    api.delete(f"/contacts/{contact_id}")
