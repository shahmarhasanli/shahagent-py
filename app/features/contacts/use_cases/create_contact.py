"""POST /contacts: create a contact. BE: Contacts/Cqrs/CreateContact."""

from fastapi import APIRouter, status
from pydantic import BaseModel, EmailStr

from app.core.deps import DB
from app.features.contacts.dependencies import ContactManagerCtx
from app.features.contacts.models import Contact, ContactChannel
from app.features.contacts.schemas import ContactChannelIn, ContactOut

router = APIRouter()


class ContactIn(BaseModel):
    name: str = ""
    email: EmailStr | None = None
    phone: str | None = None
    language: str | None = None
    notes: str | None = None
    attributes: dict = {}
    channels: list[ContactChannelIn] = []


@router.post("", response_model=ContactOut, status_code=status.HTTP_201_CREATED)
async def create_contact(body: ContactIn, ctx: ContactManagerCtx, db: DB):
    contact = Contact(**body.model_dump(exclude={"channels"}))
    contact.channels = [ContactChannel(**c.model_dump()) for c in body.channels]
    db.add(contact)
    await db.commit()
    await db.refresh(contact, ["channels"])
    return contact
