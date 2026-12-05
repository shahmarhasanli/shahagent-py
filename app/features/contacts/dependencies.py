from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import requires
from app.features.contacts.models import Contact

ContactReaderCtx = requires("contacts.read")
ContactManagerCtx = requires("contacts.manage")


async def get_contact_or_404(db: AsyncSession, contact_id: str) -> Contact:
    """Load a contact that isn't soft-deleted. The session is already scoped to the workspace."""
    contact = await db.scalar(select(Contact).where(Contact.id == contact_id, Contact.is_deleted.is_(False)))
    if contact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Contact not found")
    return contact
