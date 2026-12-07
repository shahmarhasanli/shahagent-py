"""Feature modules, one folder per ShahAgent-BE `Features/<Module>` (vertical slices).

Each module:
    models.py         SQLAlchemy entities owned by the module
    schemas.py        DTOs shared by several slices or other modules (e.g. ContactOut)
    service.py        domain logic reused across slices or called by other modules (optional)
    dependencies.py   shared loaders/guards such as get_<thing>_or_404 (optional)
    use_cases/<verb>_<noun>.py
                      one slice per use case: request model, endpoint and logic together,
                      exposing `router = APIRouter()`. Mirrors BE `Features/<Module>/Cqrs/<UseCase>`.
    router.py         composes the slices into `router` with the module's prefix and tags

Adding a module = create the folder and add its name here. Models and routers load from this list.
"""

import importlib

from fastapi import APIRouter

FEATURES = [
    "workspaces",
    "roles",
    "auth",
    "contacts",
    "conversations",
    "ai",
    "knowledge",
    "widget",
    "mcp_connectors",
    "api_tools",
    "subagents",
    "workflows",
    "api_keys",
]


def load_models() -> None:
    """Import every feature's models so SQLAlchemy knows all tables and relationships."""
    for name in FEATURES:
        try:
            importlib.import_module(f"app.features.{name}.models")
        except ModuleNotFoundError as e:
            if e.name != f"app.features.{name}.models":
                raise


def feature_routers() -> list[APIRouter]:
    """Each feature's composed `router`, in FEATURES order."""
    return [importlib.import_module(f"app.features.{name}.router").router for name in FEATURES]


def _feature_workers() -> list:
    """Background workers: a feature may have `worker.py` exposing `worker` with start()/stop()."""
    workers = []
    for name in FEATURES:
        try:
            workers.append(importlib.import_module(f"app.features.{name}.worker").worker)
        except ModuleNotFoundError as e:
            if e.name != f"app.features.{name}.worker":
                raise
    return workers


def start_workers() -> None:
    for w in _feature_workers():
        w.start()


async def stop_workers() -> None:
    for w in reversed(_feature_workers()):
        await w.stop()
