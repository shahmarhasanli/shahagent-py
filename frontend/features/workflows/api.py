from core import api


def list_workflows() -> list[dict]:
    return api.get("/workflows")


def get_workflow(workflow_id: str) -> dict:
    return api.get(f"/workflows/{workflow_id}")


def create_workflow(body: dict) -> dict:
    return api.post("/workflows", json=body)


def update_workflow(workflow_id: str, changes: dict) -> dict:
    return api.patch(f"/workflows/{workflow_id}", json=changes)


def delete_workflow(workflow_id: str) -> None:
    return api.delete(f"/workflows/{workflow_id}")


def step_catalog() -> list[dict]:
    """Tools a step can use, with input schemas and whether the signed-in member may use them."""
    return api.get("/workflows/step-catalog")


def start_run(workflow_id: str, input_: dict) -> dict:
    return api.post(f"/workflows/{workflow_id}/runs", json={"input": input_})


def list_runs(workflow_id: str) -> list[dict]:
    return api.get(f"/workflows/{workflow_id}/runs")


def get_run(run_id: str) -> dict:
    return api.get(f"/workflows/runs/{run_id}")


def cancel_run(run_id: str) -> dict:
    return api.post(f"/workflows/runs/{run_id}/cancel")


def ai_settings() -> dict:
    """The workspace's AI settings, for the providers this server offers (open to every member)."""
    return api.get("/ai/settings")


def members() -> list[dict]:
    """The workspace's members, to show who started a run (open to every member)."""
    return api.get("/workspace/members")


def public_api_url() -> str:
    """Where outside systems call the public API (API keys), for the example on the page."""
    return f"{api.API_URL}/api/v1"
