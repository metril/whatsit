"""What every AI service looks like from outside. Messages here are ours, never the server's."""

from dataclasses import dataclass
from typing import Literal, Protocol

Kind = Literal[
    "auth",
    "credit",
    "rate_limit",
    "connection",
    "refusal",
    "truncated",
    "invalid_response",
    "unsupported",
    "rejected",
]
BoxStyle = Literal["pixels", "yx1000", "none"]
PauseReason = Literal[
    "ai_off", "limit", "no_price", "bad_key", "no_credit", "unsupported", "unreachable", "busy"
]
# left, top, width, height, each 0 to 1 of the whole picture
Box = tuple[float, float, float, float]

MESSAGES: dict[str, str] = {
    "auth": "The AI service rejected the key.",
    "credit": "The AI service says the account is out of credit or over its spending limit.",
    "rate_limit": "The AI service is limiting requests.",
    "connection": "Could not reach the AI service, or it had a server error.",
    "refusal": "The AI service declined to read this picture.",
    "truncated": "The AI service ran out of room before it finished its answer.",
    "invalid_response": "The AI service sent an answer that could not be understood.",
    "unsupported": "This model cannot be used to read pictures here.",
    "rejected": "The AI service refused the request.",
}


class AiError(Exception):
    """A call that gave no usable answer. `sent` is False only when nothing can have reached the
    service; `tokens` is (input, output) when the service said what it counted."""

    def __init__(
        self,
        kind: Kind,
        *,
        retry_after: float | None = None,
        sent: bool = True,
        tokens: tuple[int, int] | None = None,
        message: str | None = None,
    ) -> None:
        super().__init__(message or MESSAGES[kind])
        self.kind: Kind = kind
        self.retry_after = retry_after
        self.sent = sent
        self.tokens = tokens
        self.status: int | None = None  # the HTTP status, when the service answered


@dataclass(frozen=True)
class Pause:
    reason: PauseReason
    message: str


@dataclass(frozen=True)
class AiImage:
    jpeg: bytes
    width: int
    height: int
    label: str = ""  # said just before the picture, e.g. "Photo 1, 400 x 300 pixels:"


@dataclass(frozen=True)
class Prompt:
    system: str  # "{box_rule}" is filled in by the provider
    user: str


@dataclass(frozen=True)
class Reply:
    text: str
    input_tokens: int | None
    output_tokens: int | None


class Provider(Protocol):
    name: str  # the settings id: anthropic, openai, gemini, ollama, openai_compat
    model: str
    at_once: int
    timeout_s: float
    box_style: BoxStyle

    def fit(self, width: int, height: int) -> tuple[int, int]:
        """The size to send; never larger than the picture."""
        ...

    def image_tokens(self, width: int, height: int) -> int:
        """An upper bound, for reserving money."""
        ...

    async def call(
        self, prompt: Prompt, images: list[AiImage], schema: dict, max_output: int
    ) -> Reply: ...
