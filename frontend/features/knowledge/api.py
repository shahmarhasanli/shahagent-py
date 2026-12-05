import json

from core import api


def list_documents() -> list[dict]:
    return api.get("/knowledge/documents")


def add_text_document(title: str, content: str, tags: list[str]) -> dict:
    return api.post("/knowledge/documents/text", json={"title": title, "content": content, "tags": tags})


def upload_document(filename: str, data: bytes, mime: str | None, title: str | None, tags: list[str]) -> dict:
    form = {"tags": json.dumps(tags), **({"title": title} if title else {})}
    files = {"file": (filename, data, mime or "application/octet-stream")}
    return api.post("/knowledge/documents/upload", data=form, files=files)


def reprocess_document(document_id: str) -> dict:
    return api.post(f"/knowledge/documents/{document_id}/reprocess")


def delete_document(document_id: str) -> None:
    api.delete(f"/knowledge/documents/{document_id}")


def search(q: str, top_k: int = 5) -> list[dict]:
    return api.get("/knowledge/search", params={"q": q, "top_k": top_k})
