"""Sizes are never guessed. One is kept only when it is written in the text the AI read."""

import re

NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
JOINER = re.compile(r"\s*[xX×*/\-–]\s*")  # what joins the numbers of one size
# Letters or inch and foot marks right after a number are its unit; "x" before a number is not.
UNIT = re.compile(r"(?<=\d)\s*(?![xX×]\s*\d)([^\W\d_]+|[\"'″′])")
_SAME = {"inches": "in", "inch": "in", '"': "in", "″": "in", "feet": "ft", "'": "ft", "′": "ft",
         "lbs": "lb", "metre": "m", "metres": "m", "meter": "m", "meters": "m",
         "millimetre": "mm", "millimetres": "mm", "millimeter": "mm", "millimeters": "mm",
         "μm": "µm"}  # fmt: skip
FASTENERS = ("screw", "bolt", "nut", "washer", "drill bit", "rivet", "nail", "threaded rod",
             "hex key", "anchor", "dowel")  # fmt: skip
FASTENER = re.compile(
    r"(?<![a-z])(?:"
    + "|".join(w.replace(" ", r"[\s-]+") for w in FASTENERS)
    + r")(?:e?s)?(?![a-z]|-[a-z])",
    re.I,
)
_NOT_FASTENERS = re.compile(
    r"nut\s+butter|nail\s+(?:polish|gun|clippers?|file|art|varnish)|bolt\s+cutters?"
    r"|screw[\s-]+drivers?|nut\s+crackers?",
    re.I,
)

# Sizes written in free text.
_N = r"(?:\d+[-\s])?\d+/\d+(?:-\d+)?|\d+(?:[.,]\d+)?[½¼¾]?|[½¼¾]"
_U = (
    r"(?i:mm|millimet(?:re|er)s?|cm|centimet(?:re|er)s?|met(?:re|er)s?|inch(?:es)?|ft|feet)"
    r"|\"|″|m"
)
_ITEM = rf"(?:{_N})"
_WITH_UNIT = rf"(?:{_N})\s?(?:{_U})(?![A-Za-z])"
_MAYBE_UNIT = rf"(?:{_N})(?:\s?(?:{_U})(?![A-Za-z]))?"
_X = r"\s*[x×]\s*"
_BEFORE = r"(?<![\w.,/#])"
_PLAIN = re.compile(
    rf"{_BEFORE}(?:{_WITH_UNIT}(?:{_X}{_MAYBE_UNIT})*|{_MAYBE_UNIT}(?:{_X}{_MAYBE_UNIT})+)"
)
_FASTENER_SIZE = re.compile(
    rf"(?<![\w])(?:M(?:{_N})|#\d+(?:-\d+)?)(?:{_X}{_MAYBE_UNIT})*(?:\s?(?:{_U})(?![A-Za-z]))?(?![\w])"
)


def _num(token: str) -> str:
    return token.replace(",", ".")


def units(text: str) -> set[str]:
    return {_SAME.get(u.lower(), u.lower()) for u in UNIT.findall(text)}


def is_fastener(name: str) -> bool:
    return FASTENER.search(_NOT_FASTENERS.sub(" ", name)) is not None


def _run_found(wanted: list[str], text: str, mixed: list[bool]) -> bool:
    """The numbers appear in the text in this order, next to each other, with only separators."""
    spans = [(m.start(), m.end(), _num(m.group())) for m in NUMBER.finditer(text)]
    for i in range(len(spans) - len(wanted) + 1):
        run = spans[i : i + len(wanted)]
        if [r[2] for r in run] != wanted:
            continue
        if all(
            _joined(text, a, b, m)
            for (a, b), m in zip(zip(run, run[1:], strict=False), mixed, strict=True)
        ):
            return True
    return False


def _joined(text: str, a: tuple, b: tuple, mixed: bool) -> bool:
    gap = text[a[1] : b[0]]
    if JOINER.fullmatch(gap):
        return True
    # a bare space only inside a mixed fraction (1 1/4), and only if the size itself has one there
    return mixed and gap.isspace() and text[b[1] : b[1] + 1] == "/"


def readable(size: str, size_text: str) -> bool:
    """The size's numbers are in `size_text` as one run; a size without numbers is a whole word."""
    if not size or not size_text:
        return False
    found = list(NUMBER.finditer(size))
    wanted = [_num(m.group()) for m in found]
    if wanted:
        mixed = [
            size[a.end() : b.start()].isspace() and size[b.end() : b.end() + 1] == "/"
            for a, b in zip(found, found[1:], strict=False)
        ]
        return _run_found(wanted, size_text, mixed)
    return re.search(rf"(?<!\w){re.escape(size)}(?!\w)", size_text, re.I) is not None


def unit_confirmed(size: str, size_text: str) -> bool:
    return units(size) <= units(size_text)


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def strip_sizes(text: str, kept: str, fastener: bool) -> str:
    """Sizes written in free text come out, unless they are the kept size."""

    def drop(m: re.Match) -> str:
        return m.group() if kept and _flat(m.group()) == _flat(kept) else ""

    if fastener:
        text = _FASTENER_SIZE.sub(drop, text)
    text = _PLAIN.sub(drop, text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,;:.])", r"\1", text)
    text = re.sub(r"([,;:])(\s*[,;:])+", r"\1", text)
    return text.strip(" ,;:-–/")
