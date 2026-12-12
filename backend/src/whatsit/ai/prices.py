"""What a million tokens cost. Defaults live here so updates reach everyone; an admin's edits are
kept in the `ai_prices` setting as "provider:model" -> [input, output] and win over these."""

import re
from typing import NamedTuple

CHECKED = "2026-12-12"
MAX_PRICE = 10000.0

# (input, output) dollars per million tokens, per provider id and model.
DEFAULTS: dict[str, dict[str, tuple[float, float]]] = {
    "anthropic": {
        "claude-fable-5-2": (8, 40),
        "claude-opus-5-5": (4, 20),
        "claude-sonnet-5-5": (2, 10),
        "claude-haiku-5-5": (0.10, 0.50),
        "claude-haiku-4-5": (1, 5),
    },
    "openai": {
        "gpt-6.3-astra": (8, 40),
        "gpt-6.2-sol": (2, 10),
        "gpt-6.1-terra": (1, 5),
        "gpt-6-luna": (0.10, 0.50),
        "gpt-5.4-mini": (0.75, 4.50),
    },
    # Paid tier. gemini-3.8-flash is half this until 31 December 2026; the January price is used
    # so the limit stays safe.
    "gemini": {
        "gemini-4-carbon": (4, 20),
        "gemini-4-neon": (3, 15),
        "gemini-4-hydrogen": (1.50, 7.50),
        "gemini-3.8-flash": (1.50, 7.50),
        "gemini-3.5-flash-lite": (0.30, 2.50),
    },
}
_DATED = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")


class Rate(NamedTuple):
    input_usd: float
    output_usd: float


def key(provider: str, model: str) -> str:
    return f"{provider}:{model}"


def lookup(provider: str, model: str, edited: dict | None) -> Rate | None:
    """Dollars per million tokens, or None for a cloud model nobody has priced.

    Exact model first, then without a trailing date; an admin's price beats the default for the
    same name. Local (Ollama) is always free; Compatible is free unless given a price.
    """
    if provider == "ollama":
        return Rate(0, 0)
    edited = edited or {}
    for name in dict.fromkeys((model, _DATED.sub("", model))):
        if (found := edited.get(key(provider, name))) is not None:
            return Rate(float(found[0]), float(found[1]))
        if (found := DEFAULTS.get(provider, {}).get(name)) is not None:
            return Rate(*found)
    return Rate(0, 0) if provider == "openai_compat" else None
