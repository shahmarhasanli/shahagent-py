"""DTOs shared by several contacts slices or other modules. Slice-only requests live in their slice."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.features.contacts.models import ChannelType


class ContactChannelIn(BaseModel):
    type: ChannelType
    value: str
    is_primary: bool = False


class ContactChannelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    type: ChannelType
    value: str
    is_primary: bool


class ContactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    email: str | None
    phone: str | None
    language: str | None
    notes: str | None
    attributes: dict
    channels: list[ContactChannelOut]
    created_at: datetime
