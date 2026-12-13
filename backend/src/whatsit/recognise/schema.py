"""What the AI is asked to return, and what the app keeps of it."""

from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from whatsit.ai.types import Box
from whatsit.schemas import Tag


def _word(value: object) -> object:
    """Claude does not promise the case of an enum word."""
    return value.strip().lower() if isinstance(value, str) else value


Source = Annotated[
    Literal["packaging", "label", "ruler", "caliper", "none"], BeforeValidator(_word)
]


def _all_required(schema: dict) -> None:
    """The provider wants every field asked for, though an answer without `new_tags` is kept."""
    schema["required"] = list(schema["properties"])


class CustomValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    value: str


class Found(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)

    name: str
    description: str
    manufacturer: str
    model_number: str
    serial_number: str
    size: str
    size_source: Source
    size_text: str
    needs_size: bool
    quantity: int
    assortment: bool
    tags: list[str]
    new_tags: list[str] = Field(default_factory=list)
    custom: list[CustomValue] = Field(default_factory=list)
    notes: str
    sure: bool
    photo: int
    box: list[int]


class Recognised(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Found]


@dataclass(frozen=True)
class Item:
    """One thing the AI found, after the rules: the Draft fields."""

    name: str
    description: str
    manufacturer: str
    model_number: str
    serial_number: str
    size: str
    quantity: int
    tags: list[Tag]
    new_tags: list[str]
    notes: str
    photo_id: str | None
    box: Box | None
    checks: list[str]
    custom: dict[str, str] = field(default_factory=dict)  # Homebox custom field name -> value
