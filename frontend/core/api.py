"""Thin HTTP client for the shahagent-py API, used by the Streamlit staff app.

Every staff call sends `Authorization: Bearer <token>` and `X-Tenant-Id: <workspace id>`,
the same as any other client. The frontend never talks to the database directly, so
workspace isolation stays enforced by the API.
"""

import os
from typing import Any

import httpx
import streamlit as st

# 127.0.0.1, not localhost: on Windows "localhost" tries IPv6 first and uvicorn listens on IPv4,
# which adds about 2 seconds to every new connection.
API_URL = os.environ.get("SHAHAGENT_API_URL", "http://127.0.0.1:8000").rstrip("/")


@st.cache_resource
def _client() -> httpx.Client:
    # One pooled client per server process, so page reruns reuse open connections.
    return httpx.Client(base_url=f"{API_URL}/api", timeout=60)


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text or resp.reason_phrase
    detail = body.get("detail", body) if isinstance(body, dict) else body
    if isinstance(detail, list):  # FastAPI validation errors
        return "; ".join(f"{'.'.join(str(p) for p in e.get('loc', [])[1:])}: {e.get('msg')}" for e in detail)
    return str(detail)


def _headers(tenant: bool = True) -> dict[str, str]:
    headers: dict[str, str] = {}
    token = st.session_state.get("token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if tenant and st.session_state.get("workspace_id"):
        headers["X-Tenant-Id"] = st.session_state["workspace_id"]
    return headers


def request(method: str, path: str, *, tenant: bool = True, **kwargs) -> Any:
    try:
        resp = _client().request(method, path, headers=_headers(tenant), **kwargs)
    except httpx.HTTPError as e:
        raise ApiError(0, f"Cannot reach the API at {API_URL}: {e}") from e
    if resp.status_code == 401 and st.session_state.get("token"):
        # Token expired or revoked: drop it so the app shows the login screen again.
        st.session_state.pop("token", None)
    if resp.is_error:
        raise ApiError(resp.status_code, _detail(resp))
    if resp.status_code == 204 or not resp.content:
        return None
    return resp.json()


def get(path: str, **kw) -> Any:
    return request("GET", path, **kw)


def post(path: str, **kw) -> Any:
    return request("POST", path, **kw)


def patch(path: str, **kw) -> Any:
    return request("PATCH", path, **kw)


def put(path: str, **kw) -> Any:
    return request("PUT", path, **kw)


def delete(path: str, **kw) -> Any:
    return request("DELETE", path, **kw)
