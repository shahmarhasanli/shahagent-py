"""Contacts module: composes its use-case slices into one router.

Queries need no tenant_id filter: the request session is bound to the workspace (app.core.tenancy).
"""

from fastapi import APIRouter

from app.features.contacts.use_cases import (
    create_contact,
    delete_contact,
    get_contact,
    list_contacts,
    update_contact,
)

PREFIX = "/contacts"
router = APIRouter(tags=["contacts"])
for use_case in (list_contacts, create_contact, get_contact, update_contact, delete_contact):
    router.include_router(use_case.router, prefix=PREFIX)
