"""Validated request shapes for the merchant portal API."""

from __future__ import annotations

import re
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


class ParcelInput(BaseModel):
    weight_kg: float = Field(gt=0)
    volume_m3: float = Field(gt=0)

    model_config = {"extra": "forbid"}


class SendOrderBody(BaseModel):
    parcel_confirmed: bool
    parcel: Optional[ParcelInput] = None
    internal_ref: Optional[str] = None

    model_config = {"extra": "forbid"}


class RejectOrderBody(BaseModel):
    reason_code: Literal["out_of_stock", "invalid_customer_details", "unable_to_fulfil", "customer_requested", "other"]
    note: Optional[str] = Field(default=None, max_length=500)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def other_requires_note(self):
        if self.reason_code == "other" and not (self.note or "").strip():
            raise ValueError("note is required when reason_code is other")
        return self


class BulkSendBody(BaseModel):
    order_ids: list[UUID] = Field(min_length=1, max_length=50)
    parcel_confirmed: bool

    model_config = {"extra": "forbid"}


class LabelsBody(BaseModel):
    order_ids: list[UUID] = Field(min_length=1, max_length=50)

    model_config = {"extra": "forbid"}


class CompanyContactPatch(BaseModel):
    contact_email: Optional[EmailStr] = None
    contact_phone: Optional[str] = Field(default=None, max_length=16)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def require_a_change(self):
        if not self.model_fields_set:
            raise ValueError("At least one contact field is required")
        if self.contact_phone is not None and not re.fullmatch(r"\+[1-9][0-9]{7,14}", self.contact_phone):
            raise ValueError("contact_phone must be E.164 format")
        return self


class TeamMemberCreate(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(default=None, max_length=16)

    model_config = {"extra": "forbid"}

    @field_validator("full_name")
    @classmethod
    def trim_full_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("full_name is required")
        return value

    @model_validator(mode="after")
    def exactly_one_identifier(self):
        if (self.email is None) == (self.phone is None):
            raise ValueError("Provide exactly one of email or phone")
        if self.phone is not None and not re.fullmatch(r"\+[1-9][0-9]{7,14}", self.phone):
            raise ValueError("phone must be E.164 format")
        return self


class TeamMemberPatch(BaseModel):
    member_role: Literal["owner", "member"]

    model_config = {"extra": "forbid"}


class ReadNotificationsBody(BaseModel):
    ids: Optional[list[UUID]] = None
    all: bool = False

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def one_read_selector(self):
        if self.all == (self.ids is not None):
            raise ValueError("Provide ids or all=true")
        return self

\n