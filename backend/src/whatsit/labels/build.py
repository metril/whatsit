"""A label definition from the AI's choice and the facts. Code writes every link and id."""

import re
import unicodedata

from whatsit.labels.schema import LabelChoice, LabelFacts, LabelKind, Tape

NO_ASSET = {"", "000-000"}
PATH_JOIN = " › "
LINE_JOIN = " · "
NAME_MAX, LOCATION_MAX, TEXT_LINE_MAX, TEXT_LINES, ASSET_MAX, QR_MAX = 120, 160, 200, 3, 32, 512


def _clean(text: str | None, limit: int) -> str:
    """No control or invisible characters, one space between words, cut to `limit`."""
    out = []
    for ch in text or "":
        kind = unicodedata.category(ch)
        if ch in "\t\n\r\v\f" or kind in ("Zl", "Zp"):
            out.append(" ")
        elif kind not in ("Cc", "Cf"):
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()[:limit].strip()


def _has_asset(facts: LabelFacts) -> bool:
    return _clean(facts.asset_id, ASSET_MAX) not in NO_ASSET


def kinds_for(facts: LabelFacts, offered: set[str]) -> list[LabelKind]:
    """The kinds this item can have, among the types the label maker offers."""
    kinds: list[LabelKind] = []
    if "homebox_asset" in offered and _has_asset(facts):
        kinds.append("id_tag")
    if "homebox_location" in offered:
        kinds.append("name_qr")
    if "text" in offered:
        kinds.append("text")
    return kinds


def _place(facts: LabelFacts) -> str:
    return PATH_JOIN.join(p for p in (_clean(x, 80) for x in facts.place_path) if p)


def build_definition(choice: LabelChoice, facts: LabelFacts, tape: Tape, homebox_url: str) -> dict:
    base = homebox_url.rstrip("/")
    name = _clean(choice.name, NAME_MAX) or _clean(facts.name, NAME_MAX) or "Item"
    line = _clean(choice.line, LOCATION_MAX)
    place = _place(facts) if choice.show_place else ""
    kind = choice.kind
    if kind == "id_tag" and not _has_asset(facts):
        kind = "name_qr"
    envelope = {"tape": {"width_mm": tape.width_mm, "family": tape.family}}
    if kind == "text":
        lines = [_clean(x, TEXT_LINE_MAX) for x in (name, line, place)]
        lines = [x for x in lines if x][:TEXT_LINES]
        return {"type": "text", **envelope, "params": {"lines": lines, "bold": choice.bold}}
    second = _clean(LINE_JOIN.join(x for x in (line, place) if x), LOCATION_MAX)
    if kind == "id_tag":
        asset = _clean(facts.asset_id, ASSET_MAX)
        params = {
            "asset_id": asset,
            "name": name,
            "location": second,
            "qr_data": f"{base}/a/{asset}"[:QR_MAX],
            "show_qr": choice.show_qr,
        }
        return {"type": "homebox_asset", **envelope, "params": params}
    params = {
        "name": name,
        "path": second,
        "qr_data": f"{base}/item/{_clean(facts.item_id, 64)}"[:QR_MAX],
        "show_qr": choice.show_qr,
    }
    return {"type": "homebox_location", **envelope, "params": params}
