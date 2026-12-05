"""Permission guards shared by workspaces slices."""

from app.core.deps import requires

MembersManagerCtx = requires("members.manage")
