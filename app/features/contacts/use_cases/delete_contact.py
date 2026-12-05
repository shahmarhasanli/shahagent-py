"""DELETE /contacts/{id}: soft-delete a contact, like the .NET app. BE: Contacts/Cqrs/DeleteContact."""

from fastapi import APIRouter, status

from app.core.deps import DB
from app.features.contacts.dependencies import ContactManagerCtx, get_contact_or_404

router = APIRouter()


@router.delete("/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contact(contact_id: str, ctx: ContactManagerCtx, db: DB):
    contact = await get_contact_or_404(db, contact_id)
    contact.is_deleted = True
    await db.commit()
