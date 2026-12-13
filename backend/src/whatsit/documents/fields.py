"""The Homebox fields a document can fill, and how an item's value shows."""

from typing import Any

from whatsit.documents.schema import DocField

HOMEBOX: dict[DocField, str] = {
    "purchase_date": "purchaseDate",
    "purchase_from": "purchaseFrom",
    "purchase_price": "purchasePrice",
    "warranty_expires": "warrantyExpires",
    "warranty_details": "warrantyDetails",
}
_DATES = ("purchase_date", "warranty_expires")


def current_value(item: dict[str, Any], field: DocField) -> str | None:
    """What the item has in this field, or None when it is empty (`""`, 0 or a zero date)."""
    if field == "warranty_expires" and item.get("lifetimeWarranty") is True:
        return "lifetime"  # no expiry to fill: the warranty never ends
    value = item.get(HOMEBOX[field])
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return f"{value:.2f}".rstrip("0").rstrip(".") if value else None
    if not isinstance(value, str) or not value.strip() or value.startswith("0001-01-01"):
        return None
    text = value.strip()
    return text[:10] if field in _DATES else text[:300]
