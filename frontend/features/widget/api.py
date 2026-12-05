from core import api


def list_widgets() -> list[dict]:
    return api.get("/widgets")


def create_widget(body: dict) -> dict:
    return api.post("/widgets", json=body)


def update_widget(widget_id: str, body: dict) -> dict:
    return api.patch(f"/widgets/{widget_id}", json=body)


def demo_url(widget_key: str) -> str:
    return f"{api.API_URL}/demo/widget?key={widget_key}"
