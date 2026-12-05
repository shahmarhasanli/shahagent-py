import streamlit as st

from core.i18n import t
from core.ui import call, can
from features.roles import api


def _perm_label(code: str) -> str:
    return t("permission_" + code.replace(".", "_"))


def _role_form(key: str, assignable: list[str], role: dict | None = None) -> dict | None:
    """Name, description and permissions; returns the values when submitted."""
    with st.form(key, clear_on_submit=role is None):
        name = st.text_input(t("role_name"), value=role["name"] if role else "")
        description = st.text_input(t("role_description"), value=role["description"] if role else "")
        permissions = st.multiselect(
            t("role_permissions"),
            assignable,
            default=[p for p in (role["permissions"] if role else []) if p in assignable],
            format_func=_perm_label,
            help=t("role_permissions_help"),
        )
        active = st.toggle(t("role_active"), value=role["is_active"], help=t("role_active_help")) if role else True
        if st.form_submit_button(t("save") if role else t("create"), type="primary") and name.strip():
            return {"name": name.strip(), "description": description, "permissions": permissions, "is_active": active}
    return None


def _roles(admin: bool, assignable: list[str]) -> list[dict]:
    st.subheader(t("custom_roles"))
    st.caption(t("custom_roles_help"))
    roles = call(api.list_roles) or []
    if not roles:
        st.caption(t("no_roles"))
    for role in roles:
        state = "" if role["is_active"] else f" · {t('role_inactive')}"
        perms = ", ".join(_perm_label(p) for p in role["permissions"]) or t("no_extra_permissions")
        with st.expander(f"**{role['name']}**{state} · {perms}"):
            if role["description"]:
                st.caption(role["description"])
            if not admin:
                continue
            values = _role_form(f"role_edit_{role['id']}", assignable, role)
            if values and call(api.update_role, role["id"], **values, success=t("saved")):
                st.rerun()
            if st.button(t("delete"), key=f"role_del_{role['id']}", help=t("delete_role_help")):
                call(api.delete_role, role["id"], success=t("deleted"))
                st.rerun()
    if admin:
        with st.expander(t("new_role")):
            values = _role_form("role_new", assignable)
            if values:
                values.pop("is_active")
                if call(api.create_role, **values, success=t("saved")):
                    st.rerun()
    return roles


def _members(admin: bool, roles: list[dict]) -> None:
    st.subheader(t("who_has_which_role"))
    names = {r["id"]: r["name"] for r in roles}
    for member in call(api.list_members) or []:
        left, right = st.columns([2, 3], vertical_alignment="center")
        left.markdown(f"**{member['full_name']}**  \n{member['email']} · {t('role_' + member['base_role'])}")
        if admin and roles:
            chosen = right.multiselect(
                t("custom_roles"),
                list(names),
                default=[r for r in member["role_ids"] if r in names],
                format_func=names.get,
                key=f"member_roles_{member['user_id']}",
                label_visibility="collapsed",
            )
            if sorted(chosen) != sorted(member["role_ids"]):
                if call(api.set_member_roles, member["user_id"], chosen, success=t("saved")):
                    st.rerun()
        else:
            right.write(", ".join(names.get(r, "?") for r in member["role_ids"]) or "—")


def _agent_defaults(admin: bool, assignable: list[str]) -> None:
    st.subheader(t("agent_defaults"))
    st.caption(t("agent_defaults_help"))
    defaults = call(api.get_agent_defaults)
    if defaults is None:
        return
    if not admin:
        st.write(", ".join(_perm_label(p) for p in defaults["permissions"]) or "—")
        return
    with st.form("agent_defaults"):
        chosen = st.multiselect(
            t("role_permissions"),
            assignable,
            default=[p for p in defaults["permissions"] if p in assignable],
            format_func=_perm_label,
            label_visibility="collapsed",
        )
        if not defaults["is_default"]:
            st.caption(t("agent_defaults_custom"))
        save, reset = st.columns([1, 4])
        if save.form_submit_button(t("save"), type="primary"):
            if call(api.set_agent_defaults, chosen, success=t("saved")):
                st.rerun()
        if reset.form_submit_button(t("reset_defaults")):
            if call(api.set_agent_defaults, reset=True, success=t("saved")):
                st.rerun()


def render() -> None:
    st.title(t("roles"))
    st.caption(t("roles_intro"))
    admin = can("roles.manage")
    permissions = call(api.list_permissions) or []
    assignable = [p["code"] for p in permissions if p["assignable"]]
    _agent_defaults(admin, assignable)
    roles = _roles(admin, assignable)
    _members(admin, roles)
