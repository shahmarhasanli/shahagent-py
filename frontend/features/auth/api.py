from core import api


def login(email: str, password: str) -> dict:
    return api.post("/auth/login", json={"email": email, "password": password}, tenant=False)


def register(*, full_name: str, workspace_name: str, email: str, password: str) -> dict:
    body = {"full_name": full_name, "workspace_name": workspace_name, "email": email, "password": password}
    return api.post("/auth/register", json=body, tenant=False)


def me() -> dict:
    return api.get("/auth/me", tenant=False)
