"""What a chat may ask Homebox for, and what one message has read so far."""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from whatsit.schemas import Place, Tag

MAX_READS = 12  # Homebox reads for one message, beyond the tree, the tag list and the seed search
MAX_ROWS = 10  # rows a search gives back
PLACE_ROWS = 50  # rows, and place ids, in one place read
MAX_ROUNDS = 2  # read rounds before the AI must answer
MAX_TEXT = 500  # characters in one message
MAX_MESSAGES = 50  # in one chat
KEEP_DAYS = 30  # chats go this long after their last message
MAX_PLACES = 200  # places offered to the AI as p1..p200
FIELD_CHARS = 200  # each text field of a row
SEARCH_MIN, SEARCH_MAX = 2, 60


class Read(BaseModel):
    """One read the AI asks for. `arg` is a search text, or a ref from the lists it was sent."""

    model_config = ConfigDict(extra="forbid")

    tool: Literal["search", "place", "item"]
    arg: str = Field(min_length=1, max_length=100)


@dataclass
class Ledger:
    """One message's reads: refs to what was read (raw Homebox rows, never shown as they are),
    and the reads used so far."""

    items: dict[str, dict] = field(default_factory=dict)  # i1... -> the item as read
    places: dict[str, Place] = field(default_factory=dict)  # p1...
    tags: dict[str, Tag] = field(default_factory=dict)  # t1...
    used: int = 0
    seeded: bool = False  # the one free search of this message has been used
