from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Named(BaseModel):
    id: int
    name: str


class ChoicesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collection_id: str = Field(max_length=100)
    tag_ids: list[int] = Field(max_length=200)
    type_ids: list[int] = Field(max_length=200)


class Choices(BaseModel):
    connected: bool
    collection_id: str | None = None
    tag_ids: list[int] = []
    type_ids: list[int] = []
    tags: list[Named] = []
    types: list[Named] = []
    checked_at: str | None = None
    problem: str | None = None
    unreachable: bool = False  # not stored: Paperless could not be asked just now


DocField = Literal[
    "purchase_date", "purchase_from", "purchase_price", "warranty_expires", "warranty_details"
]


class MatchLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=200)
    quantity: int | None = Field(ge=1, le=10000)
    unit_price: float | None = Field(ge=0)
    item: str | None  # a ref from the shortlist, or null
    reason: str = Field(max_length=200)


class MatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["receipt", "invoice", "warranty", "manual", "other"]
    vendor: str | None = Field(max_length=120)
    purchase_date: date | None
    warranty_months: int | None = Field(ge=0, le=600)
    warranty_details: str | None = Field(max_length=200)
    lines: list[MatchLine] = Field(max_length=60)
