"""DTOs shared by several slices. Slice-only requests and responses live in their slice."""

from pydantic import BaseModel, ConfigDict


# Used by both create and update.
class WidgetIn(BaseModel):
    name: str
    brand_name: str = ""
    welcome_title: str | None = None
    welcome_message: str | None = None
    primary_color: str | None = None
    allowed_origins: list[str] = []
    require_visitor_email: bool = False
    is_enabled: bool = True


class WidgetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    widget_key: str
    name: str
    brand_name: str
    welcome_title: str
    welcome_message: str
    primary_color: str
    allowed_origins: list
    require_visitor_email: bool
    is_enabled: bool
