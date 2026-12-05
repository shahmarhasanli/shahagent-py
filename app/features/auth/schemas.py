"""DTOs shared by several auth slices. Slice-only requests live in their slice."""

from pydantic import BaseModel, ConfigDict

from app.features.workspaces.models import User
from app.features.workspaces.schemas import WorkspaceOut


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    workspaces: list[WorkspaceOut]


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str


def user_workspaces(user: User) -> list[WorkspaceOut]:
    return [WorkspaceOut(id=m.tenant.id, name=m.tenant.name, slug=m.tenant.slug, role=m.role) for m in user.memberships]
