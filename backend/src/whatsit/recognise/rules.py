"""The rules code enforces on what the AI says. Its output is untrusted text."""

import re
import unicodedata

from whatsit.ai.types import AiError
from whatsit.recognise import sizes
from whatsit.recognise.schema import Found, Item
from whatsit.schemas import Tag

MAX_ITEMS = 30
LIMITS = {"name": 255, "manufacturer": 255, "model_number": 255, "serial_number": 255,
          "description": 1000, "notes": 1000, "size": 60}  # fmt: skip
MAX_QUANTITY = 100_000
MAX_NEW_TAGS = 2
NEW_TAG_LENGTH = 50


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


CUSTOM_CHARS = 255


def clean_found(
    f: Found, known: dict[str, Tag] | None = None, custom: dict[str, str] | None = None
) -> Item | None:
    """None when the item has no name. Picture and box are set by the caller. `custom` maps the
    codes that were asked for to Homebox field names; any other code is dropped."""
    text = {k: clean_text(getattr(f, k), n) for k, n in LIMITS.items()}
    if not text["name"]:
        return None
    size = text["size"]
    size_text = clean_text(f.size_text, 200)
    if f.size_source == "none" or not sizes.readable(size, size_text):
        size = ""
    checks: list[str] = []
    fastener = sizes.is_fastener(text["name"])
    if not size and not f.assortment and (f.needs_size or fastener):
        checks.append("size_needed")
    if size and (
        f.size_source in ("ruler", "caliper") or not sizes.unit_confirmed(size, size_text)
    ):
        checks.append("size_unconfirmed")
    if f.assortment:
        checks.append("assortment")
    if not f.sure:
        checks.append("ai_unsure")
    name = sizes.strip_sizes(text["name"], size, fastener) or "Unnamed item"
    tags: list[Tag] = []
    for code in f.tags:
        tag = (known or {}).get(code.strip())
        if tag is not None and tag not in tags:
            tags.append(tag)
    new_tags: list[str] = []
    if known is not None:  # without the list of tags, "a tag the list lacks" means nothing
        by_name = {t.name.casefold(): t for t in known.values()}
        for raw in f.new_tags:
            word = clean_text(raw, NEW_TAG_LENGTH)
            if not word or word.casefold() in {n.casefold() for n in new_tags}:
                continue
            if (old := by_name.get(word.casefold())) is not None:
                if old not in tags:
                    tags.append(old)
            elif len(new_tags) < MAX_NEW_TAGS:
                new_tags.append(word)
    if new_tags:
        checks.append("new_tag")
    filled: dict[str, str] = {}
    for got in f.custom if custom else []:
        field_name = custom.get(got.code.strip())
        value = clean_text(got.value, CUSTOM_CHARS)
        if field_name is not None and value and field_name not in filled:
            filled[field_name] = value
    return Item(
        name=name,
        description=sizes.strip_sizes(text["description"], size, fastener),
        manufacturer=text["manufacturer"],
        model_number=text["model_number"],
        serial_number=text["serial_number"],
        size=size,
        quantity=min(max(f.quantity, 1), MAX_QUANTITY),
        tags=tags,
        new_tags=new_tags,
        notes=sizes.strip_sizes(text["notes"], size, fastener),
        photo_id=None,
        box=None,
        checks=checks,
        custom=filled,
    )


def too_many(count: int) -> None:
    if count > MAX_ITEMS:
        raise AiError("truncated")
