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
