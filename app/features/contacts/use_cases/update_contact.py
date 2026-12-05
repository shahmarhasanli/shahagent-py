"""PATCH /contacts/{id}: change a contact's details. BE: Contacts/Cqrs/UpdateContact."""

from fastapi import APIRouter
from pydantic import BaseModel, EmailStr

from app.core.deps import DB
from app.features.contacts.dependencies import ContactManagerCtx, get_contact_or_404
from app.features.contacts.schemas import ContactOut

router = APIRouter()


class ContactUpdate(BaseModel):
    name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    language: str | None = None
    notes: str | None = None
    attributes: dict | None = None


@router.patch("/{contact_id}", response_model=ContactOut)
async def update_contact(contact_id: str, body: ContactUpdate, ctx: ContactManagerCtx, db: DB):
    contact = await get_contact_or_404(db, contact_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(contact, key, value)
    await db.commit()
    await db.refresh(contact, ["channels"])
    return contact
