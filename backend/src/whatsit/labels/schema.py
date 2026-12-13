"""What the AI returns for a label, the facts it is shown, and the label maker's words."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from whatsit.schemas import Tape

__all__ = ["LabelChoice", "LabelFacts", "LabelKind", "RenderWarning", "Tape"]

LabelKind = Literal["id_tag", "name_qr", "text"]


class RenderWarning(BaseModel):
    code: str
    severity: Literal["info", "warning"]
    message: str


class LabelChoice(BaseModel):
    """No field for a link or an id: code builds both."""

    model_config = ConfigDict(extra="forbid")

    kind: LabelKind
    name: str = Field(min_length=1, max_length=60)
    line: str = Field(max_length=80)
    show_place: bool
    show_qr: bool
    bold: bool


@dataclass(frozen=True)
class LabelFacts:
    draft_id: str
    item_id: str
    asset_id: str | None
    place_path: list[str]
    name: str
    description: str
    manufacturer: str
    model_number: str
    size: str
    quantity: int
