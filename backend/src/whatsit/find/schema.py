from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Short = Annotated[str, Field(max_length=60)]
Word = Annotated[str, Field(max_length=40)]


class Look(BaseModel):
    """What the AI sees in the photo."""

    model_config = ConfigDict(extra="forbid")

    nothing: bool  # nothing here that could be found
    name: str = Field(max_length=80)
    maker: str = Field(max_length=80)
    model: str = Field(max_length=80)
    text: list[Short] = Field(max_length=6)  # words read on the thing
    words: list[Word] = Field(max_length=8)  # what someone would type to search for it


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: str  # a ref from the shortlist
    reason: str = Field(min_length=1, max_length=160)
    likely: bool


class Rank(BaseModel):
    model_config = ConfigDict(extra="forbid")

    picks: list[Pick] = Field(max_length=5)
