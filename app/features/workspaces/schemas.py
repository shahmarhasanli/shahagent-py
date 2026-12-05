"""DTOs shared by several slices or other modules. Slice-only requests live in their slice."""

from pydantic import BaseModel, ConfigDict

from app.features.workspaces.models import Role


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    slug: str
    role: Role | None = None
    # The caller's permissions here (base role + custom roles). Only on GET /workspace.
    permissions: list[str] = []


class MemberOut(BaseModel):
    user_id: str
    email: str
    full_name: str
    role: Role
