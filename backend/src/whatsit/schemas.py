import unicodedata
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Provider = Literal["anthropic", "openai", "gemini", "ollama", "openai_compat"]


def _encodable(value: str | None) -> str | None:
    """A lone surrogate cannot be sent as UTF-8; saved, it would break every settings read."""
    if value is not None:
        try:
            value.encode()
        except UnicodeEncodeError:
            raise ValueError("contains characters that cannot be stored") from None
    return value


Text = Annotated[str, AfterValidator(_encodable)]


def check_url(value: str | None, *, plain: bool = True) -> str | None:
    """`plain`: no credentials, query or fragment (service addresses are only joined to paths)."""
    # Messages must never include the value: it ends up in API responses and logs.
    if value is None:
        return None
    _encodable(value)
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises for a port that is not a number in 0-65535
    except ValueError:  # its own message quotes part of the URL, credentials included
        raise ValueError("must be an http(s) URL, e.g. https://example.com") from None
    if parts.scheme not in ("http", "https") or not parts.netloc or any(c.isspace() for c in value):
        raise ValueError("must be an http(s) URL, e.g. https://example.com")
    if plain and ("@" in parts.netloc or "?" in value or "#" in value):
        raise ValueError("must not contain a user name, password, query or fragment")
    return value


def clean_url(value: str | None) -> str | None:
    value = check_url(value)
    return value.rstrip("/") if value else value


def _secret_text(value: str | None) -> str | None:
    """Pasted keys keep no surrounding whitespace; what remains must be sendable in a header."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("must not be blank; send null to clear")
    if not all("!" <= ch <= "~" for ch in value):
        raise ValueError("must be plain ASCII text, without spaces or control characters")
    return value


def _oidc_secret_text(value: str | None) -> str | None:
    """Client secrets may hold spaces and any printable ASCII; only the ends are trimmed."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("must not be blank; send null to clear")
    if not all(" " <= ch <= "~" for ch in value):
        raise ValueError("must be printable ASCII text, without control characters")
    return value


# Secret fields: never shown in a repr; only null clears; trimmed and plain ASCII.
Secret = Annotated[str | None, Field(repr=False), AfterValidator(_secret_text)]


# The OIDC client secret is whatever the provider issued, so it is checked less strictly.
OidcSecret = Annotated[str | None, Field(repr=False), AfterValidator(_oidc_secret_text)]


class Tape(BaseModel):
    width_mm: float
    family: Literal["tze", "hse_2_1", "hse_3_1"] = "tze"


BUILT_IN = (
    "name", "description", "manufacturer", "model_number", "serial_number", "size", "quantity",
    "notes", "tags",
)  # fmt: skip
BuiltIn = Literal[
    "name", "description", "manufacturer", "model_number", "serial_number", "size", "quantity",
    "notes", "tags",
]  # fmt: skip
MAX_CUSTOM = 10
RULE_CHARS = 300


def _one_line(value: str) -> str:
    """Admin text for a prompt: no control or invisible characters, one space between words."""
    kept = [
        " " if ch.isspace() else ch
        for ch in value
        if unicodedata.category(ch) not in ("Cc", "Cf") or ch.isspace()
    ]
    return " ".join("".join(kept).split())


def _rule_text(value: str) -> str:
    from whatsit.compose import mentions_fence

    _encodable(value)
    text = _one_line(value)
    if len(text) > RULE_CHARS:
        raise ValueError(f"must be at most {RULE_CHARS} characters")
    if mentions_fence(text):
        raise ValueError("must not contain the fixed sentence of the prompt")
    return text


RuleText = Annotated[str, AfterValidator(_rule_text)]


class CustomRule(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: str
    rule: RuleText = ""

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        text = _rule_text(value)
        if not text or len(text) > 100:
            raise ValueError("must be 1 to 100 characters")
        return text


class CustomField(BaseModel):
    name: str
    type: Literal["text"] = "text"  # the only kind whatsit writes


class FieldRules(BaseModel):
    """What the admin says about each field, and the Homebox custom fields the AI may fill."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    fields: dict[BuiltIn, RuleText] = Field(default_factory=dict)
    custom: list[CustomRule] = Field(default_factory=list, max_length=MAX_CUSTOM)

    @field_validator("fields")
    @classmethod
    def _fields(cls, value: dict[str, str]) -> dict[str, str]:
        return {k: v for k, v in value.items() if v}

    @field_validator("custom")
    @classmethod
    def _custom(cls, value: list[CustomRule]) -> list[CustomRule]:
        names = [r.name.casefold() for r in value]
        if len(set(names)) != len(names):
            raise ValueError("names must differ, ignoring capital letters")
        return value


class SettingsIn(BaseModel):
    """What the settings API may change. null clears; unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    public_url: str | None = None
    homebox_url: str | None = None
    paperless_url: str | None = None
    labelmaker_url: str | None = None
    labelmaker_key: Secret = None
    label_tape: Tape | None = None
    ai_provider: Provider | None = None
    ai_model: Text | None = None
    monthly_limit_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    ai_send_tags: bool | None = None
    ai_mode: Literal["continuous", "batch"] | None = None
    barcode_lookup: bool | None = None
    photo_keep_days: int | None = Field(default=None, ge=1, le=365, strict=True)
    anthropic_key: Secret = None
    openai_key: Secret = None
    gemini_key: Secret = None
    ollama_url: str | None = None
    compat_url: str | None = None
    compat_key: Secret = None
    field_rules: FieldRules | None = None

    @field_validator(
        "public_url", "homebox_url", "paperless_url", "labelmaker_url", "ollama_url", "compat_url"
    )
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return clean_url(value)


class InternalSettingsIn(SettingsIn):
    """Fields only the auth flow may write; never exposed through the settings API."""

    oidc_issuer: str | None = None
    oidc_client_id: Text | None = None
    oidc_client_secret: OidcSecret = None
    oidc_admin_group: Text | None = None
    oidc_active: bool | None = None
    session_secret: Secret = None
    photos_id: Text | None = None

    @field_validator("oidc_issuer")
    @classmethod
    def _issuer(cls, value: str | None) -> str | None:
        # Kept exactly as entered: OIDC compares issuers exactly, and some end in a slash.
        return check_url(value, plain=False)


class User(BaseModel):
    id: int
    name: str
    email: str | None
    is_admin: bool


class Tag(BaseModel):
    id: str
    name: str


class Me(BaseModel):
    state: Literal["setup", "signed_out", "signed_in"]
    user: User | None = None


class SetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    code: str


class OidcIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    issuer: str
    client_id: Text = Field(min_length=1)
    client_secret: OidcSecret = None
    admin_group: Text = Field(min_length=1)

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, value: str) -> str:
        # Exactly as entered: the provider's issuer is compared character for character.
        return check_url(value, plain=False) or value


class TestResult(BaseModel):
    __test__ = False  # not a pytest class, despite the name

    ok: bool
    message: str
    models: list[str] | None = None


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    token: Secret

    @field_validator("token")
    @classmethod
    def _required(cls, value: str | None) -> str:
        if not value:
            raise ValueError("a token is required")
        return value


class SecretState(BaseModel):
    set: bool


class OidcOut(BaseModel):
    issuer: str | None
    client_id: str | None
    client_secret: SecretState
    admin_group: str | None
    active: bool


class AiOut(BaseModel):
    provider: Provider | None
    model: str | None
    monthly_limit_usd: float | None
    ai_send_tags: bool
    ai_mode: Literal["continuous", "batch"]
    barcode_lookup: bool
    anthropic_key: SecretState
    openai_key: SecretState
    gemini_key: SecretState
    ollama_url: str | None
    compat_url: str | None
    compat_key: SecretState


class PriceIn(BaseModel):
    """One price, dollars per million tokens. Both null puts the default back."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    provider: Literal["anthropic", "openai", "gemini", "openai_compat"]
    model: Text = Field(min_length=1, max_length=200)
    input_usd: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)
    output_usd: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)

    @model_validator(mode="after")
    def _both_or_neither(self) -> "PriceIn":
        if (self.input_usd is None) != (self.output_usd is None):
            raise ValueError("give both prices, or neither to use the default")
        return self


class Price(BaseModel):
    provider: Provider
    model: str
    input_usd: float
    output_usd: float
    edited: bool


class PriceList(BaseModel):
    checked: str
    prices: list[Price]


class PersonUse(BaseModel):
    name: str
    calls: int
    usd: float


class Usage(BaseModel):
    month: str
    limit_usd: float | None
    spent_usd: float
    reserved_usd: float
    unpriced_calls: int
    people: list[PersonUse]


class Settings(BaseModel):
    public_url: str | None
    oidc: OidcOut
    homebox_url: str | None
    paperless_url: str | None
    labelmaker_url: str | None
    labelmaker_key: SecretState
    label_tape: Tape
    photo_keep_days: int
    photos_note: str | None
    ai: AiOut
    field_rules: FieldRules


class Conn(BaseModel):
    server_configured: bool
    connected: bool
    account: str | None
    needs_reconnect: bool = False


class Connections(BaseModel):
    homebox: Conn
    paperless: Conn


class Collection(BaseModel):
    id: str
    name: str


class Collections(BaseModel):
    collections: list[Collection]
    stale: bool


class Place(BaseModel):
    id: str
    name: str
    children: list["Place"]


def normal_name(value: str) -> str:
    """How two place names are compared: trimmed, case and repeated spaces ignored."""
    return " ".join(value.split()).casefold()


def place_name(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 255:
        raise ValueError("must be 1 to 255 characters")
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        raise ValueError("must not contain control characters")
    return value


class PlaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: Text
    parent_id: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return place_name(value)

    @field_validator("parent_id")
    @classmethod
    def _parent(cls, value: str | None) -> str | None:
        return None if value is None else uuid_text(value)


def uuid_text(value: str) -> str:
    try:
        return str(UUID(value))
    except ValueError:
        raise ValueError("must be an id") from None


class Receipt(BaseModel):
    id: str
    sha256: str
    bytes: int


class Photo(BaseModel):
    id: str
    group_id: str
    state: Literal["stored", "ready", "unreadable"]
    width: int | None
    height: int | None
    taken_at: str
    taken_by: str
    purged: bool = False


class Group(BaseModel):
    id: str
    place_id: str | None
    place_path: list[str]
    photos: list[Photo]


class AutoSave(BaseModel):
    by: str
    at: str


class AutoSaveIn(BaseModel):
    on: bool


class AiModeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["continuous", "batch"]


class Session(BaseModel):
    id: str
    collection: Collection
    created_by: str
    created_at: str
    finished: bool
    groups: list[Group]
    auto_save: AutoSave | None = None
    ai_mode: Literal["continuous", "batch"] = "continuous"


class SessionSummary(BaseModel):
    id: str
    created_by: str
    created_at: str
    finished: bool
    photo_count: int
    cover_photo_id: str | None
    to_review: int = 0
    to_save: int = 0
    to_print: int = 0


class SessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    collection_id: str

    @field_validator("collection_id")
    @classmethod
    def _collection(cls, value: str) -> str:
        return uuid_text(value)


class FinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    finished: bool


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    place_id: str | None = None
    place_path: list[Text] = Field(max_length=16)

    @field_validator("place_id")
    @classmethod
    def _place(cls, value: str | None) -> str | None:
        return None if value is None else uuid_text(value)

    @field_validator("place_path")
    @classmethod
    def _path(cls, value: list[str]) -> list[str]:
        return [place_name(name) for name in value]


# -- reading photos with AI ----------------------------------------------------------------------

Check = Literal[
    "size_needed",
    "size_unconfirmed",
    "assortment",
    "ai_unsure",
    "duplicate",
    "new_tag",
    "unchecked",
]
PauseReason = Literal[
    "ai_off", "limit", "no_price", "bad_key", "no_credit", "unsupported", "unreachable", "busy"
]


class PauseOut(BaseModel):
    reason: PauseReason
    message: str


class AiStatus(BaseModel):
    """`on` says a service is set up, not that it is working: `paused` says why it is held."""

    on: bool
    provider: str | None
    sends: list[str]
    paused: PauseOut | None


class GroupAi(BaseModel):
    state: Literal["waiting", "reading", "held", "paused", "done", "failed", "unread"]
    message: str | None
    stale: bool
    photos_read: int


DraftState = Literal["ready", "approved", "saving", "saved", "skipped", "save_failed"]


class Duplicate(BaseModel):
    kind: Literal["homebox", "draft"]
    id: str
    name: str
    why: Literal["serial", "model", "name"]
    url: str | None


class Draft(BaseModel):
    id: str
    group_id: str
    by: Literal["ai", "person"]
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
    custom: dict[str, str]
    photo_id: str | None
    box: tuple[float, float, float, float] | None
    checks: list[Check]
    duplicates: list[Duplicate]
    state: DraftState
    revision: int
    approved_by: str | None
    problem: str | None
    crop: tuple[float, float, float, float] | None  # what will be cut; None is the whole photo
    homebox_url: str | None
    note: str | None
    sure: bool
    target_id: str | None
    target_name: str | None
    add_quantity: bool
    correcting: bool
    can_undo: bool
    auto: bool
    codes: list[str]
    dropped_custom: list[str] = []  # names left out of the last edit: no longer configured


class TargetIn(BaseModel):
    """Aim a draft at an item already in Homebox (`item_id`), or back at a new one (`null`)."""

    model_config = ConfigDict(extra="forbid")

    revision: Annotated[int, Field(ge=1, le=2**31)]
    item_id: Annotated[str, AfterValidator(uuid_text)] | None
    add_quantity: bool = False


class ItemHit(BaseModel):
    id: str
    name: str
    place: str
    url: str | None


class SureOut(BaseModel):
    approved: int
    left: int


class DraftsOut(BaseModel):
    groups: dict[str, GroupAi]
    drafts: list[Draft]


class HandDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
        AfterValidator(_encodable),
    ]
    quantity: Annotated[int, Field(ge=1, le=9999)] = 1


def _limited(high: int, low: int = 0) -> StringConstraints:
    return StringConstraints(strip_whitespace=True, min_length=low, max_length=high)


Name255 = Annotated[str, _limited(255, 1), AfterValidator(_encodable)]
Short255 = Annotated[str, _limited(255), AfterValidator(_encodable)]
Long1000 = Annotated[str, _limited(1000), AfterValidator(_encodable)]
Size60 = Annotated[str, _limited(60), AfterValidator(_encodable)]
NewTag = Annotated[str, _limited(50, 1), AfterValidator(_encodable)]
TagId = Annotated[str, _limited(100, 1), AfterValidator(_encodable)]


MIN_CROP_SIDE = 0.02


def _crop(value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    left, top, width, height = value
    if not all(0 <= v <= 1 for v in value):
        raise ValueError("must be four numbers from 0 to 1")
    if width < MIN_CROP_SIDE or height < MIN_CROP_SIDE:
        raise ValueError("must be at least 2% of the photo wide and high")
    if left + width > 1 + 1e-9 or top + height > 1 + 1e-9:
        raise ValueError("must be inside the photo")
    return value


class DraftEdit(BaseModel):
    """Only what is sent changes; `crop: null` goes back to the automatic crop."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    revision: Annotated[int, Field(ge=1, le=2**31)]
    name: Name255 = ""
    description: Long1000 = ""
    manufacturer: Short255 = ""
    model_number: Short255 = ""
    serial_number: Short255 = ""
    size: Size60 = ""
    notes: Long1000 = ""
    quantity: Annotated[int, Field(ge=1, le=100000)] = 1
    tags: list[TagId] = Field(default_factory=list, max_length=50)
    photo_id: Annotated[str, AfterValidator(uuid_text)] = ""
    crop: Annotated[tuple[float, float, float, float], AfterValidator(_crop)] | None = None
    size_action: Literal["confirm", "no_size"] | None = None
    new_tags: list[NewTag] = Field(default_factory=list, max_length=10)
    dup_action: Literal["different"] | None = None
    custom: dict[Name255, Short255] | None = Field(default=None, max_length=MAX_CUSTOM)


class CorrectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: Annotated[int, Field(ge=1, le=2**31)]
    words: Annotated[str, Field(min_length=1, max_length=500)]


class MergePick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, AfterValidator(uuid_text)]
    revision: Annotated[int, Field(ge=1, le=2**31)]


class MergeIn(BaseModel):
    """The first draft chosen is kept; the others (1 to 9) are folded into it."""

    model_config = ConfigDict(extra="forbid")

    keep: MergePick
    others: Annotated[list[MergePick], Field(min_length=1, max_length=9)]


class RevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: Annotated[int, Field(ge=1, le=2**31)]


class UndoIn(RevisionIn):
    anyway: bool = False


LabelState = Literal["waiting", "designing", "ready", "failed"]
LabelKindName = Literal["id_tag", "name_qr", "text"]


class Printed(BaseModel):
    by: str
    at: str


class Label(BaseModel):
    id: str
    draft_id: str
    name: str
    photo_id: str | None
    photo_purged: bool = False
    crop: tuple[float, float, float, float] | None
    state: LabelState
    stale: bool
    kind: LabelKindName | None
    lines: list[str]
    show_qr: bool
    warnings: list[str]
    problem: str | None
    picked: bool
    revision: int
    printed: Printed | None


class Print(BaseModel):
    id: str
    by: str
    state: Literal["sending", "printing", "done", "failed"]
    label_ids: list[str]
    printed_ids: list[str]
    problem: str | None
    created_at: str


class PrintIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: Annotated[str, Field(min_length=8, max_length=64)]


class LabelsOut(BaseModel):
    labels: list[Label]
    tape: Tape
    prints: list[Print]
    ready: bool


class AdjustIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: Annotated[int, Field(ge=1, le=2**31)]
    words: Annotated[str, Field(min_length=1, max_length=300)]


class PickIn(RevisionIn):
    on: bool


class FoundItem(BaseModel):
    id: str
    name: str
    place: list[str]  # top down; [] when Homebox can't say
    reason: str
    likely: bool
    url: str | None


class Found(BaseModel):
    state: Literal["found", "not_found", "nothing"]
    looked_for: str
    results: list[FoundItem]  # at most 5, best first


TidyField = Literal["name", "description", "manufacturer", "model_number", "notes", "tags", "place"]
TidyState = Literal[
    "queued",
    "suggesting",
    "ready",
    "none",
    "failed",
    "saving",
    "saved",
    "undone",
    "dismissed",
    "gone",
]


class TidyPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    place_id: str | None = Field(default=None, max_length=100)
    inside: bool = True
    q: str | None = Field(default=None, max_length=200)


class Candidate(BaseModel):
    id: str
    name: str
    place: list[str]  # top down; [] when Homebox can't say
    score: int
    reasons: list[str]


class TidyPreview(BaseModel):
    items: list[Candidate]  # at most 200, worst first
    total: int  # what Homebox says matches, which may be more than was read
    capped: bool = False  # the walk hit its read cap: `total` is at least this


class TidyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_ids: list[str] = Field(min_length=1, max_length=500)  # the cap of 25 is checked in start
    photos: bool = False
    places: bool = False

    @field_validator("item_ids")
    @classmethod
    def _ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(uuid_text(v) for v in value))


class TidySuggestion(BaseModel):
    field: TidyField
    now: str | None
    value: str
    reason: str
    sure: bool
    fills: bool
    changed: bool


class TagPick(BaseModel):
    id: str | None
    name: str
    new: bool
    sure: bool


class ApproveIn(RevisionIn):
    request_id: str = Field(min_length=1, max_length=100)  # the same press again writes once
    fields: list[Literal["name", "description", "manufacturer", "model_number", "notes"]] = Field(
        default=[], max_length=5
    )
    tags: list[str] = Field(default=[], max_length=20)  # by name, from this suggestion
    place: bool = False


class TidyPlace(BaseModel):
    id: str
    path: list[str]
    now: list[str]
    reason: str
    changed: bool


class TidyItem(BaseModel):
    id: str
    item_id: str
    name: str
    url: str | None
    revision: int
    state: TidyState
    suggestions: list[TidySuggestion] = []
    tags: list[TagPick] = []
    place: TidyPlace | None = None
    applied: list[TidyField] = []
    problem: str | None = None
    saved_at: str | None = None
    reached: bool = False  # a save whose reply was lost: Homebox already holds the change
    superseded: bool = False  # a newer save of this item replaced this unconfirmed one
    recovered: bool = False  # saved by reading Homebox back after a lost reply


class Tidy(BaseModel):
    id: str
    collection_id: str
    photos: bool
    places: bool
    created_at: str
    items: list[TidyItem]
    origin: Literal["tidy", "chat"] = "tidy"
    chat_id: str | None = None


class Cited(BaseModel):
    id: str
    name: str
    place: list[str]  # top down; [] when Homebox can't say
    url: str | None


class Part(BaseModel):
    text: str | None = None
    item: str | None = None  # a Cited id


class Proposal(BaseModel):
    tidy_id: str
    items: list[TidyItem]
    skipped: list[str]


class ChatMessage(BaseModel):
    id: str
    role: Literal["person", "whatsit"]
    text: str
    parts: list[Part]
    cited: list[Cited]
    proposal: Proposal | None
    created_at: str


class Chat(BaseModel):
    id: str
    collection_id: str
    created_at: str
    messages: list[ChatMessage]


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    request_id: str = Field(min_length=1, max_length=100)  # the same send again answers once


class ChatSummary(BaseModel):
    id: str
    collection_id: str
    created_at: str
    title: str
    count: int
    touched_at: str


PromptName = Literal[
    "recognise", "correct", "label", "match", "find_look", "find_rank", "tidy", "chat"
]
TryInput = Literal["photo", "photo_words", "photo_collection", "document", "item", "question"]


class PromptView(BaseModel):
    name: PromptName
    title: str
    text: str  # what is sent now: the saved text, or the default
    default_text: str
    fixed: str  # always sent last; shown, never editable
    edited: bool
    version: int
    default_improved: bool  # edited, and the built-in default has changed since
    try_input: TryInput


class PromptVersionOut(BaseModel):
    id: int
    text: str
    note: Literal["edited", "restored", "reset", "kept"]
    saved_by: str | None  # the display name and nothing else
    saved_at: str


class PromptIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    text: str
    version: int


class VersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    version: int


class TryRow(BaseModel):
    label: str
    value: str


class TryRows(BaseModel):
    rows: list[TryRow]
    error: str | None  # why this side has no rows; the other side may still have them


class TryOut(BaseModel):
    current: TryRows
    draft: TryRows
