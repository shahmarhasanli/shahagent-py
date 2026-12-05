from core import api


def list_members() -> list[dict]:
    return api.get("/workspace/members")


def add_member(*, full_name: str, email: str, password: str, role: str) -> dict:
    body = {"full_name": full_name, "email": email, "password": password, "role": role}
    return api.post("/workspace/members", json=body)
