"""GET /contacts: list and search contacts. BE: Contacts/Cqrs/ListContacts."""

from fastapi import APIRouter, Query
from sqlalchemy import func, or_, select

from app.core.deps import DB
from app.features.contacts.dependencies import ContactReaderCtx
from app.features.contacts.models import Contact
from app.features.contacts.schemas import ContactOut

router = APIRouter()


@router.get("", response_model=list[ContactOut])
async def list_contacts(
    ctx: ContactReaderCtx, db: DB, q: str | None = None, limit: int = Query(50, le=200), offset: int = 0
):
    stmt = select(Contact).where(Contact.is_deleted.is_(False))
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(func.lower(Contact.name).like(like), func.lower(Contact.email).like(like), Contact.phone.like(like))
        )
    rows = await db.scalars(stmt.order_by(Contact.created_at.desc()).limit(limit).offset(offset))
    return rows.all()
