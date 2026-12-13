"""What Homebox's product lookup says about the barcodes on a group's photos, as hints.

A hint is information for the reading, never an instruction and never copied into a field by code.
Never raises and never waits long: a lookup that fails is left out and not remembered.
"""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

from whatsit.codes import MAX_LOOKUPS, Code, product_code
from whatsit.db import Database
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxError
from whatsit.recognise.rules import clean_text
from whatsit.schemas import User
from whatsit.spending import stamp

log = logging.getLogger(__name__)

FRESH = timedelta(days=30)
GIVE_UP_S = 5.0
FIELDS = (("name", 120), ("manufacturer", 80), ("model", 80))


def _product(rows: list[dict]) -> dict[str, str]:
    """The first answer that has a name: {name, manufacturer, model}, each cleaned and short."""
    for row in rows:
        inner = row.get("item") if isinstance(row.get("item"), dict) else {}
        raw = {
            "name": inner.get("name") or row.get("name"),
            "manufacturer": row.get("manufacturer") or inner.get("manufacturer"),
            "model": row.get("modelNumber") or inner.get("modelNumber"),
        }
        got = {k: clean_text(raw[k], n) if isinstance(raw[k], str) else "" for k, n in FIELDS}
        if got["name"]:
            return got
    return {}


async def _cached(db: Database, code: str, now: datetime) -> dict[str, str] | None:
    row = await db.fetchone("SELECT found, fetched_at FROM barcodes WHERE code = ?", (code,))
    if row is None:
        return None
    try:
        if timedelta(0) <= now - datetime.fromisoformat(row["fetched_at"]) < FRESH:
            return json.loads(row["found"])
    except (ValueError, TypeError):
        pass
    return None


async def hints_for(
    app_state,
    user: User | None,
    collection_id: str,
    photos: list[tuple[int, list[Code]]],
    *,
    now: datetime | None = None,
) -> list[str]:
    """`photos` are (number in the prompt, its codes). One sentence per product that is known."""
    try:
        if user is None or not app_state.settings.get().barcode_lookup:
            return []
        now = now or datetime.now(UTC)
        wanted: list[tuple[int, str]] = []
        for number, found in photos:
            for code in found:
                gtin = product_code(code)
                if gtin and all(gtin != w[1] for w in wanted):
                    wanted.append((number, gtin))
        wanted = wanted[:MAX_LOOKUPS]
        out, client = [], None
        for number, code in wanted:
            product = await _cached(app_state.db, code, now)
            if product is None:
                try:
                    async with asyncio.timeout(GIVE_UP_S):
                        if client is None:
                            await app_state.memberships.require(user, collection_id)
                            client = await app_state.memberships.client(user, collection_id)
                        product = _product(await client.barcode(code))
                except (TimeoutError, ApiError, HomeboxError):
                    continue  # not remembered: asked again next time
                await app_state.db.execute(
                    "INSERT INTO barcodes (code, found, fetched_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(code) DO UPDATE SET found = excluded.found, "
                    "fetched_at = excluded.fetched_at",
                    (code, json.dumps(product), stamp(now)),
                )
            if product:
                says = ", ".join(v for v in product.values() if v)
                out.append(
                    f"Barcode {code} on photo {number}: Homebox's product lookup says {says}."
                )
        return out
    except Exception:
        log.warning("barcodes could not be looked up", exc_info=False)
        return []
