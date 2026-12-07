"""API tools: connections under /tools/api-connections, their tools under /tools/api-tools.

Reading needs tools.read; connecting, defining, importing from OpenAPI, publishing and test calls
need tools.manage.
"""

from fastapi import APIRouter

from app.features.api_tools.use_cases import (
    create_connection,
    create_tool,
    delete_connection,
    delete_tool,
    get_connection,
    import_openapi,
    list_connections,
    preview_openapi,
    test_connection,
    test_tool,
    update_connection,
    update_tool,
)

router = APIRouter(tags=["api tools"])
for use_case in (
    list_connections,
    create_connection,
    get_connection,
    update_connection,
    delete_connection,
    test_connection,
    preview_openapi,
    import_openapi,
):
    router.include_router(use_case.router, prefix="/tools/api-connections")
for use_case in (create_tool, update_tool, delete_tool, test_tool):
    router.include_router(use_case.router, prefix="/tools/api-tools")
