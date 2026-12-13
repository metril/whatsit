from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from whatsit.schemas import uuid_text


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


class Proposal(BaseModel):
    field: DocField
    value: str
    current: str | None  # what the item has now; None when empty or not read
    replace: bool


class LineItem(BaseModel):
    id: str
    name: str


class ReceiptLine(BaseModel):
    id: str
    text: str
    quantity: int | None
    unit_price: float | None
    item: LineItem | None
    reason: str
    proposals: list[Proposal]
    shared: bool  # the item is also on an earlier line
    state: Literal["waiting", "saved", "failed"]
    problem: str | None


class ReceiptSummary(BaseModel):
    id: str
    doc_id: int
    title: str
    created: str | None
    sender: str | None
    link: str
    state: Literal["queued", "matching", "ready", "failed", "saving", "saved", "dismissed"]
    revision: int
    problem: str | None
    saved_at: str | None
    matched: int
    total: int


class Receipt(BaseModel):
    id: str
    doc_id: int
    title: str
    created: str | None
    sender: str | None
    link: str
    state: Literal["queued", "matching", "ready", "failed", "saving", "saved", "dismissed"]
    revision: int
    lines: list[ReceiptLine]
    problem: str | None
    saved_at: str | None


class ReceiptList(BaseModel):
    receipts: list[ReceiptSummary]
    checking: bool
    problem: str | None


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1, le=2**31)
    request_id: str = Field(min_length=8, max_length=64)


class LineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1, le=2**31)
    item_id: str | None
    replace: list[DocField] = Field(default=[], max_length=5)

    @field_validator("item_id")
    @classmethod
    def _item(cls, value: str | None) -> str | None:
        return None if value is None else uuid_text(value)
