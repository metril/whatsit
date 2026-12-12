"""Sizes are never guessed. One is kept only when its numbers are in the text the AI read."""

import re
from decimal import Decimal

NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
UNIT = re.compile(
    r"""(?<=\d)\s*(mm|cm|km|m|inches|inch|in|ft|feet|yd|"|″|'|′|kg|g|lbs|lb|oz|ml|l|mah|awg|v|a|w)(?![a-z])""",
    re.I,
)
_SAME = {"inches": "in", "inch": "in", '"': "in", "″": "in", "feet": "ft", "'": "ft",
         "′": "ft", "lbs": "lb"}  # fmt: skip
FASTENERS = ("screw", "bolt", "nut", "washer", "drill bit", "rivet", "nail", "threaded rod",
             "hex key", "anchor", "dowel")  # fmt: skip
FASTENER = re.compile(
    r"(?<![a-z])(?:"
    + "|".join(w.replace(" ", r"[\s-]+") for w in FASTENERS)
    + r")(?:e?s)?(?![a-z])",
    re.I,
)
_NOT_FASTENERS = re.compile(r"nut\s+butter", re.I)

_N = r"\d+(?:[.,]\d+)?"
_BEFORE = r"(?<![\w.,/#])"
_PLAIN = re.compile(
    rf"""(?:
      {_BEFORE}(?:\d+[-\s])?\d+(?:[.,/]\d+)?(?:\s*[x×]\s*{_N})*\s*(?i:mm|cm|inches|inch|ft|feet|"|″)(?![A-Za-z])
    | {_BEFORE}{_N}(?:\s*[x×]\s*{_N})+(?![\w])
    | {_BEFORE}{_N}\s?m(?![A-Za-z\d])
    )""",
    re.X,
)
_FASTENER_SIZE = re.compile(
    rf"(?<![\w])M{_N}(?:\s*[x×]\s*{_N})?(?![\w])|(?<![\w])#\d+(?:-\d+)?(?![\w])"
)


def numbers(text: str) -> set[Decimal]:
    return {Decimal(m.replace(",", ".")) for m in NUMBER.findall(text)}


def units(text: str) -> set[str]:
    return {_SAME.get(u.lower(), u.lower()) for u in UNIT.findall(text)}


def is_fastener(name: str) -> bool:
    return FASTENER.search(_NOT_FASTENERS.sub(" ", name)) is not None


def readable(size: str, size_text: str) -> bool:
    """Every number of `size` is a whole number in `size_text`; a size without numbers is a word."""
    if not size or not size_text:
        return False
    wanted = numbers(size)
    if wanted:
        return wanted <= numbers(size_text)
    return re.search(rf"(?<!\w){re.escape(size)}(?!\w)", size_text, re.I) is not None


def unit_confirmed(size: str, size_text: str) -> bool:
    return units(size) <= units(size_text)


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def strip_sizes(text: str, kept: str, fastener: bool) -> str:
    """Sizes written in free text come out, unless they are the kept size."""

    def drop(m: re.Match) -> str:
        return m.group() if kept and _flat(m.group()) == _flat(kept) else ""

    text = _PLAIN.sub(drop, text)
    if fastener:
        text = _FASTENER_SIZE.sub(drop, text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,;:.])", r"\1", text)
    text = re.sub(r"([,;:])(\s*[,;:])+", r"\1", text)
    return text.strip(" ,;:-–/")
