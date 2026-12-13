"""Plain text rules shared by code that must not reach the AI modules."""

import re
import unicodedata

NEW_TAG_LENGTH = 50  # a tag name an AI makes up: cut (chat) or refused (tidy) past this


def clean_text(text: str, limit: int) -> str:
    """No control or invisible formatting characters, one space between words, cut to `limit`."""
    out = []
    for ch in text:
        kind = unicodedata.category(ch)
        if ch in "\t\n\r\v\f" or kind in ("Zl", "Zp"):
            out.append(" ")
        elif kind not in ("Cc", "Cf"):
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()[:limit].strip()
