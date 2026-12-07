"""GET /tools/mcp-oauth/callback: where an MCP vendor sends the browser after sign-in. Public: no
staff token reaches it, so the signed `state` says which workspace and server it is for (see
oauth.py). Answers a small page in English or Azerbaijani, and discovers the server's tools."""

import html

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.tenancy import tenant_session
from app.features.mcp_connectors import oauth
from app.features.mcp_connectors.dependencies import refresh_discovery
from app.features.mcp_connectors.models import McpServer

router = APIRouter()

_TEXT = {
    "en": {
        "ok_title": "Connected",
        "ok": "{name} is connected to ShahAgent. You can close this tab and go back.",
        "fail_title": "Sign-in failed",
        "fail": "The server could not be connected: {error}",
        "close": "Close this tab and try again from the Tools page.",
    },
    "az": {
        "ok_title": "Qoşuldu",
        "ok": "{name} ShahAgent-ə qoşuldu. Bu vərəqi bağlayıb geri qayıda bilərsiniz.",
        "fail_title": "Giriş alınmadı",
        "fail": "Serverə qoşulmaq mümkün olmadı: {error}",
        "close": "Bu vərəqi bağlayın və Alətlər səhifəsindən yenidən cəhd edin.",
    },
}


def _page(request: Request, ok: bool, **values: str) -> HTMLResponse:
    lang = "az" if request.headers.get("accept-language", "").lower().startswith("az") else "en"
    text = _TEXT[lang]
    safe = {k: html.escape(v) for k, v in values.items()}
    title = text["ok_title"] if ok else text["fail_title"]
    body = text["ok"].format(**safe) if ok else text["fail"].format(**safe) + "</p><p>" + text["close"]
    page = (
        f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8"><title>{title}</title>'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<style>body{font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1rem;color:#222}"
        "h1{font-size:1.4rem}</style></head>"
        f"<body><h1>{'✓' if ok else '✕'} {title}</h1><p>{body}</p></body></html>"
    )
    return HTMLResponse(page, status_code=200 if ok else 400)


@router.get("/callback", response_class=HTMLResponse, include_in_schema=False)
async def oauth_callback(
    request: Request, state: str = "", code: str = "", error: str = "", error_description: str = ""
):
    if error or not code or not state:
        return _page(request, False, error=(error_description or error or "no authorization code")[:300])
    try:
        done = await oauth.finish(state, code)
    except oauth.OAuthError as e:
        return _page(request, False, error=str(e))
    async with tenant_session(done.tenant_id) as db:
        server = await db.get(McpServer, done.server_id)
        name = server.name if server else "MCP"
        if server is not None:
            await refresh_discovery(db, server)
    return _page(request, True, name=name)
