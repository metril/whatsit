"""What a chat may ask Homebox for, and what one message has read so far."""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from whatsit.schemas import Place, Tag

MAX_READS = 12  # Homebox reads for one message, beyond the tree, the tag list and the seed search
MAX_SENT_ROWS = 60  # item rows sent to the AI for one message, each once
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


MAX_CALLS = 3  # AI calls for one message: two may ask for reads, the last must answer
HISTORY = 6  # earlier messages sent along
MAX_ANSWER = 1200
MAX_CITES = 10


MAX_CHANGES = 25  # items in one proposal


class Change(BaseModel):
    """What the AI would change on one item read in this message. A field it leaves alone is
    null. Tags are codes t1... from the list sent; a new tag is a name; a place is a ref p1..."""

    model_config = ConfigDict(extra="forbid")

    ref: str = Field(max_length=20)
    name: str | None
    description: str | None
    notes: str | None
    manufacturer: str | None
    model_number: str | None
    tags: list[str] = Field(max_length=20)
    new_tags: list[str] = Field(max_length=10)
    place: str | None


class ProposalOut(BaseModel):
    """Changes the person asked for, per item. Data only: nothing here changes anything; a later
    step turns it into a tidy the person approves."""

    model_config = ConfigDict(extra="forbid")

    items: list[Change] = Field(max_length=MAX_CHANGES)
    reason: str = Field(max_length=200)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_ANSWER)
    cites: list[str] = Field(max_length=MAX_CITES)  # refs i1... of items read in this message
    proposal: ProposalOut | None


class Step(BaseModel):
    """Either more reads or the answer."""

    model_config = ConfigDict(extra="forbid")

    reads: list[Read] = Field(max_length=6)
    answer: Answer | None


@dataclass
class Ledger:
    """One message's reads: refs to what was read (raw Homebox rows, never shown as they are),
    and the reads used so far."""

    items: dict[str, dict] = field(default_factory=dict)  # i1... -> the item as read
    places: dict[str, Place] = field(default_factory=dict)  # p1...
    tags: dict[str, Tag] = field(default_factory=dict)  # t1...
    shown: set[str] = field(default_factory=set)  # refs whose row the AI has been sent
    used: int = 0
    seeded: bool = False  # the one free search of this message has been used
