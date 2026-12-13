"""What a tidy holds: the states an item goes through, limits on a pick, what the AI may say."""

from pydantic import BaseModel, ConfigDict, Field

from whatsit.text import NEW_TAG_LENGTH  # noqa: F401  (the one cap; re-exported)

MAX_PER_TIDY = 25
MAX_PREVIEW = 200
MAX_READ = 2000  # items read for one preview
PAGE = 100
PLACES_PER_READ = 50  # place ids sent in one request, so the address stays short
OPEN_STATES = ("queued", "suggesting", "ready", "failed", "saving")  # one open tidy per item
KEEP_DAYS = 30  # tidies go this long after their last change

MAX_TAG_CODES = 8  # tags kept from one answer
MAX_NEW_TAGS = 2
MAX_PLACES = 200  # places offered to the AI as p1..p200
REASON_CHARS = 160
LOOKS_TIDY = "Looks tidy already."
FAILED = "AI couldn't suggest anything for this item. Try again."
GONE = "This item is no longer in Homebox."
LOST = "You no longer have access to this collection in Homebox."
UNREAD = "Homebox couldn't be read for this item. Try again."
MAX_ATTEMPTS = 3


class Said(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(min_length=1, max_length=1000)
    reason: str = Field(max_length=160)
    sure: bool


class TidyResult(BaseModel):
    """What the AI may suggest. A field it has nothing better for is null. The lists are allowed
    to run a little over so that one extra tag does not sink the answer; `clean` cuts them to
    8 codes and 2 new names."""

    model_config = ConfigDict(extra="forbid")

    name: Said | None
    description: Said | None
    manufacturer: Said | None
    model_number: Said | None
    notes: Said | None
    tags: list[str] = Field(max_length=20)  # codes t1... from the list sent
    tags_sure: bool
    new_tags: list[str] = Field(max_length=10)
    place: str | None  # a ref p1... from the list sent
    place_reason: str = Field(max_length=160)
