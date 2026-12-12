"""AI services behind one interface. Nothing here is used by upload or shooting."""

from whatsit.ai.boxes import to_unit
from whatsit.ai.images import prepare
from whatsit.ai.providers.claude import Claude
from whatsit.ai.providers.compat import Compat
from whatsit.ai.providers.gemini import Gemini
from whatsit.ai.providers.ollama import Ollama
from whatsit.ai.providers.openai import OpenAI
from whatsit.ai.types import (
    AiError,
    AiImage,
    Box,
    Pause,
    PauseReason,
    Prompt,
    Provider,
    Reply,
)
from whatsit.settings import SettingsValues

__all__ = [
    "AiError", "AiImage", "Box", "Pause", "PauseReason", "Prompt", "Provider", "Reply",
    "prepare", "provider_for", "to_unit",
]  # fmt: skip


def provider_for(values: SettingsValues) -> Provider | None:
    """The chosen service, or None when the service, model, key or address is missing."""
    service, model = values.ai_provider, values.ai_model
    if not service or not model:
        return None
    match service:
        case "anthropic" if values.anthropic_key:
            return Claude(model, values.anthropic_key)
        case "openai" if values.openai_key:
            return OpenAI(model, values.openai_key)
        case "gemini" if values.gemini_key:
            return Gemini(model, values.gemini_key)
        case "ollama" if values.ollama_url:
            return Ollama(model, url=values.ollama_url)
        case "openai_compat" if values.compat_url:
            return Compat(model, values.compat_key, values.compat_url)
    return None
