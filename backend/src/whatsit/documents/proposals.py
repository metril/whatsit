"""What a document proposes for an item. Pure: it reads and writes nothing."""

from calendar import monthrange
from datetime import date

from whatsit.documents.schema import DocField, MatchResult


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text[:10]) if text else None
    except ValueError:
        return None


def add_months(start: date, months: int) -> date:
    index = start.year * 12 + start.month - 1 + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))


def proposals(
    result: MatchResult,
    doc_created: str | None,
    sender: str | None,
    unit_price: float | None = None,
) -> dict[DocField, str]:
    """What to fill in. The date is the AI's, else the document's; the end of the warranty is
    worked out here, never by the AI. Only fields with a value are listed."""
    out: dict[DocField, str] = {}
    bought = result.purchase_date or _day(doc_created)
    if bought is not None:
        out["purchase_date"] = bought.isoformat()
    if vendor := (result.vendor or sender or "").strip():
        out["purchase_from"] = vendor
    if unit_price is not None:
        out["purchase_price"] = f"{unit_price:.2f}".rstrip("0").rstrip(".") or "0"
    if bought is not None and result.warranty_months:
        out["warranty_expires"] = add_months(bought, result.warranty_months).isoformat()
    if result.warranty_details and result.warranty_details.strip():
        out["warranty_details"] = result.warranty_details.strip()
    return out
