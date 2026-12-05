import json

from core import api


def list_documents() -> list[dict]:
    return api.get("/knowledge/documents")


def add_text_document(title: str, content: str, tags: list[str], visibility: str) -> dict:
    body = {"title": title, "content": content, "tags": tags, "visibility": visibility}
    return api.post("/knowledge/documents/text", json=body)


def upload_document(
    filename: str, data: bytes, mime: str | None, title: str | None, tags: list[str], visibility: str
) -> dict:
    form = {"tags": json.dumps(tags), "visibility": visibility, **({"title": title} if title else {})}
    files = {"file": (filename, data, mime or "application/octet-stream")}
    return api.post("/knowledge/documents/upload", data=form, files=files)


def update_document(document_id: str, **changes) -> dict:
    return api.patch(f"/knowledge/documents/{document_id}", json=changes)


def get_access(document_id: str) -> dict:
    return api.get(f"/knowledge/documents/{document_id}/access")


def set_access(document_id: str, restricted: bool, role_ids: list[str], user_ids: list[str]) -> dict:
    body = {
        "restricted": restricted,
        "role_ids": role_ids if restricted else [],
        "user_ids": user_ids if restricted else [],
    }
    return api.put(f"/knowledge/documents/{document_id}/access", json=body)


def access_subjects() -> dict:
    return api.get("/knowledge/access-subjects")


def reprocess_document(document_id: str) -> dict:
    return api.post(f"/knowledge/documents/{document_id}/reprocess")


def delete_document(document_id: str) -> None:
    api.delete(f"/knowledge/documents/{document_id}")


def search(queries: list[str], audience: str = "staff", top_k: int = 5) -> list[dict]:
    return api.get("/knowledge/search", params={"q": queries, "top_k": top_k, "audience": audience})


def get_settings() -> dict:
    return api.get("/knowledge/settings")


def update_settings(**changes) -> dict:
    return api.patch("/knowledge/settings", json=changes)


def list_eval_cases() -> list[dict]:
    return api.get("/knowledge/evals")


def add_eval_case(**body) -> dict:
    return api.post("/knowledge/evals", json=body)


def update_eval_case(case_id: str, **changes) -> dict:
    return api.patch(f"/knowledge/evals/{case_id}", json=changes)


def tune_evals(audience: str = "customer") -> dict:
    return api.post("/knowledge/evals/tune", json={"audience": audience})


def delete_eval_case(case_id: str) -> None:
    api.delete(f"/knowledge/evals/{case_id}")


def run_evals(audience: str = "customer", mode: str = "retrieval") -> dict:
    return api.post("/knowledge/evals/run", json={"audience": audience, "mode": mode})


def retrieval_logs(source: str | None = None, limit: int = 30) -> list[dict]:
    params = {"limit": limit, **({"source": source} if source else {})}
    return api.get("/knowledge/retrieval-logs", params=params)
