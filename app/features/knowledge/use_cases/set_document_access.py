"""PUT /knowledge/documents/{id}/access: restrict an internal document to chosen custom roles and/or
members, or lift the restriction (knowledge.manage).

Roles and members are both optional: restricted with neither leaves the document to its uploader
and knowledge managers (owners, admins and roles with knowledge.manage), who can always read it.
Only internal documents can be restricted (422), so the customer AI never sees one. Grants are
replaced as a whole; lifting the restriction removes them. Applies at once.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeManagerCtx, get_document_or_404
from app.features.knowledge.models import KnowledgeDocument, Visibility
from app.features.knowledge.schemas import DocumentAccessOut
from app.features.roles import service as roles
from app.features.roles.models import ResourceType

router = APIRouter()


class DocumentAccessUpdate(BaseModel):
    restricted: bool
    role_ids: list[str] = Field(default_factory=list, max_length=50)
    user_ids: list[str] = Field(default_factory=list, max_length=200)


@router.put("/documents/{document_id}/access", response_model=DocumentAccessOut)
async def set_document_access(
    body: DocumentAccessUpdate,
    ctx: KnowledgeManagerCtx,
    db: DB,
    doc: KnowledgeDocument = Depends(get_document_or_404),
):
    if body.restricted:
        if doc.visibility != Visibility.INTERNAL:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Only internal (staff only) documents can be restricted"
            )
        await roles.set_grants(
            db,
            ctx.tenant_id,
            ResourceType.KNOWLEDGE_DOCUMENT,
            doc.id,
            role_ids=body.role_ids,
            user_ids=body.user_ids,
            created_by=ctx.user.id,
        )
    else:
        if body.role_ids or body.user_ids:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "Roles and members apply only to a restricted document"
            )
        await roles.delete_grants(db, ResourceType.KNOWLEDGE_DOCUMENT, doc.id)
    doc.access_restricted = body.restricted
    await db.commit()
    role_ids, user_ids = await roles.grants_for(db, ResourceType.KNOWLEDGE_DOCUMENT, doc.id)
    return DocumentAccessOut(document_id=doc.id, restricted=doc.access_restricted, role_ids=role_ids, user_ids=user_ids)
