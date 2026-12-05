"""GET /contacts/{id}: one contact. BE: Contacts/Cqrs/GetContactById."""

from fastapi import APIRouter

from app.core.deps import DB, Ctx
from app.features.contacts.dependencies import get_contact_or_404
from app.features.contacts.schemas import ContactOut

router = APIRouter()


@router.get("/{contact_id}", response_model=ContactOut)
async def get_contact(contact_id: str, ctx: Ctx, db: DB):
    return await get_contact_or_404(db, contact_id)
