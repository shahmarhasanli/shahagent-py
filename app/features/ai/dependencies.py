"""Permission guards shared by ai slices."""

from app.core.deps import requires

AiManagerCtx = requires("ai.manage")
AiDrafterCtx = requires("ai.draft")
RefundApproverCtx = requires("refunds.approve")
