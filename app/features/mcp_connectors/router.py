"""MCP connectors: servers under /tools/mcp-servers, imported tools under /tools/mcp-tools.

Reading needs tools.read; connecting, discovering, importing, publishing and test runs need
tools.manage.
"""

from fastapi import APIRouter

from app.features.mcp_connectors.use_cases import (
    create_server,
    delete_server,
    delete_tool,
    discover_tools,
    get_server,
    import_tools,
    list_servers,
    test_server,
    test_tool,
    update_server,
    update_tool,
)

router = APIRouter(tags=["mcp connectors"])
for use_case in (
    list_servers,
    create_server,
    get_server,
    update_server,
    delete_server,
    test_server,
    discover_tools,
    import_tools,
):
    router.include_router(use_case.router, prefix="/tools/mcp-servers")
for use_case in (update_tool, delete_tool, test_tool):
    router.include_router(use_case.router, prefix="/tools/mcp-tools")
