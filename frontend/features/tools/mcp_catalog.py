"""Popular servers: a grid of hosted MCP servers a workspace connects in one step, like
Shahagent-ui's MCP catalog, plus the browser sign-in that OAuth servers need.
Backend: GET/POST /tools/mcp-catalog and POST /tools/mcp-servers/{id}/oauth/start
(app/features/mcp_connectors)."""

from collections.abc import Callable

import streamlit as st

from core.i18n import t
from core.ui import call
from features.tools import api

_COLUMNS = 3
_PENDING = "mcp_sign_in"  # session key: {"server_id", "url", "name"} while a vendor sign-in is open
_NEEDS_CLIENT = "mcp_needs_client"  # session key: {key: redirect URI} when an OAuth client must be pasted


def _auth_mode(provider: dict) -> str:
    if provider.get("platform_sign_in_available"):
        return t("mcp_auth_mode_one_click")
    return t("mcp_auth_mode_token_or_sign_in") if provider["supports_access_token"] else t("mcp_auth_mode_sign_in")


def handle_sign_in(result: dict | None, name: str, key: str, open_server: Callable[[str], None]) -> None:
    """Act on a connect or sign-in answer: open the server, wait for the vendor, or say what's missing."""
    if not result:
        return
    needs_client = st.session_state.setdefault(_NEEDS_CLIENT, {})
    if result["connected"]:
        needs_client.pop(key, None)
        st.toast(t("mcp_catalog_connected", name=name))
        open_server(result["server_id"])
    elif result.get("authorize_url"):
        needs_client.pop(key, None)
        st.session_state[_PENDING] = {"server_id": result["server_id"], "url": result["authorize_url"], "name": name}
        st.rerun()
    elif result.get("needs_oauth_client"):
        needs_client[key] = result.get("redirect_uri") or ""
        st.rerun()
    elif result.get("needs_access_token"):
        st.warning(t("mcp_catalog_token_required"))
    else:
        st.warning(result.get("error") or t("mcp_catalog_connect_failed"))


def client_fields(key: str, name: str) -> dict:
    """OAuth client inputs, shown once the vendor turned out to have no automatic registration."""
    redirect = st.session_state.get(_NEEDS_CLIENT, {}).get(key)
    if redirect is None:
        return {}
    st.info(t("mcp_oauth_client_needed", name=name))
    st.text_input(t("mcp_oauth_redirect_uri"), value=redirect, disabled=True, key=f"{key}_redirect")
    client_id = st.text_input(t("mcp_oauth_client_id"), key=f"{key}_client_id")
    secret = st.text_input(t("mcp_oauth_client_secret"), type="password", key=f"{key}_client_secret")
    return {"client_id": client_id.strip() or None, "client_secret": secret.strip() or None}


@st.fragment(run_every=3)
def _wait_for_sign_in(pending: dict, open_server: Callable[[str], None]) -> None:
    server = call(api.get_mcp_server, pending["server_id"])
    if server and server["oauth_connected"]:
        st.session_state.pop(_PENDING, None)
        st.toast(t("mcp_signin_done", name=pending["name"]))
        open_server(server["id"])  # reruns the whole app
    st.caption(f"⏳ {t('mcp_signin_waiting')}")


def sign_in_panel(open_server: Callable[[str], None]) -> bool:
    """The open vendor sign-in, if any: a link to the vendor and a status that moves on by itself."""
    pending = st.session_state.get(_PENDING)
    if not pending:
        return False
    with st.container(border=True):
        st.markdown(f"**{t('mcp_signin_title', name=pending['name'])}**")
        st.caption(t("mcp_signin_help", name=pending["name"]))
        left, right = st.columns([3, 1])
        left.link_button(t("mcp_signin_open", name=pending["name"]), pending["url"], type="primary")
        if right.button(t("mcp_signin_cancel"), key="mcp_signin_cancel"):
            st.session_state.pop(_PENDING, None)
            st.rerun()
        _wait_for_sign_in(pending, open_server)
    return True


def _card(provider: dict, manage: bool, open_server: Callable[[str], None]) -> None:
    pid = provider["id"]
    with st.container(border=True):
        head = f"**{provider['name']}**"
        if provider["connected"]:
            head += f"  :green-badge[✓ {t('mcp_catalog_connected_badge')}]"
        st.markdown(head)
        st.caption(_auth_mode(provider))
        st.write(provider["description"])
        if provider["connected"] and provider["server_id"]:
            if st.button(t("mcp_catalog_open"), key=f"mcp_cat_open_{pid}", use_container_width=True):
                open_server(provider["server_id"])
            return
        if not manage:
            return
        with st.form(f"mcp_cat_{pid}", border=False):
            fields = {}
            for f in provider["fields"]:
                label = t(f"mcp_catalog_field_{f['name']}")
                if f["allowed_values"]:
                    fields[f["name"]] = st.selectbox(
                        label,
                        f["allowed_values"],
                        index=f["allowed_values"].index(f["placeholder"])
                        if f["placeholder"] in f["allowed_values"]
                        else 0,
                        format_func=lambda v: v.upper(),
                    )
                else:
                    fields[f["name"]] = st.text_input(label, placeholder=f["placeholder"])
            token = ""
            if provider["supports_access_token"]:
                token = st.text_input(
                    t("mcp_catalog_token_label"),
                    type="password",
                    placeholder=t("mcp_catalog_token_placeholder"),
                    help=t("mcp_catalog_token_hint"),
                )
            client = client_fields(f"mcp_cat_{pid}", provider["name"])
            label = t("mcp_catalog_reconnect") if provider["server_id"] else t("mcp_catalog_connect")
            if st.form_submit_button(label, type="primary", use_container_width=True):
                body = {"fields": {k: v for k, v in fields.items() if v}}
                if token.strip():
                    body["access_token"] = token.strip()
                if client.get("client_id"):
                    body["oauth_client_id"] = client["client_id"]
                    body["oauth_client_secret"] = client["client_secret"]
                result = call(api.connect_mcp_catalog, pid, body)
                handle_sign_in(result, provider["name"], f"mcp_cat_{pid}", open_server)


def render(manage: bool, open_server: Callable[[str], None], new_server: Callable[[], None]) -> None:
    st.subheader(t("mcp_catalog_title"))
    st.caption(t("mcp_catalog_help"))
    if sign_in_panel(open_server):
        return
    providers = call(api.list_mcp_catalog)
    if providers is None:
        return
    if not providers:
        st.info(t("mcp_catalog_unavailable"))
        return
    shown = providers
    if len(providers) > 6:
        query = (
            st.text_input(
                t("mcp_catalog_search"),
                key="mcp_catalog_search",
                placeholder=t("mcp_catalog_search"),
                label_visibility="collapsed",
            )
            .strip()
            .lower()
        )
        shown = [p for p in providers if query in f"{p['name']} {p['description']}".lower()]
    if not shown:
        st.caption(t("no_match"))
    for start in range(0, len(shown), _COLUMNS):
        for column, provider in zip(st.columns(_COLUMNS), shown[start : start + _COLUMNS], strict=False):
            with column:
                _card(provider, manage, open_server)
    if manage:
        st.divider()
        st.caption(t("mcp_catalog_custom_cta"))
        if st.button(f"＋ {t('mcp_new_server')}", key="mcp_cat_custom"):
            new_server()
