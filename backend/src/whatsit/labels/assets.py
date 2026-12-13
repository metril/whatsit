"""The asset id of an item that was in Homebox before Whatsit saw it.

Only reads Homebox (one item at a time) and notes the answer on the draft. Nothing is written to
Homebox from here. Opening the labels never waits longer than `ASSET_BUDGET_S` for it.
"""

import asyncio
import logging
import time

from whatsit.homebox_client import (
    HomeboxForbidden,
    HomeboxNotFound,
    HomeboxUnauthorized,
    HomeboxUnavailable,
    asset_of,
)
from whatsit.labels.design import SAVED, find_label, refit_stale
from whatsit.schemas import User

log = logging.getLogger(__name__)

MAX_READS = 50
ASSET_BUDGET_S = 3.0


async def fill_asset_ids(
    state, user: User, session_id: str, draft_ids: list[str] | None = None
) -> None:
    """Look up the asset id of saved items that have none noted and a label that is new, waiting or
    ready. `""` means "looked, none" (also for an item Homebox no longer has). Stops at the first
    sign Homebox is down, or when the budget is spent; what was not read is tried next time. A
    ready label whose choice was an ID tag is rebuilt once its id arrives."""
    db = state.db
    only = ""
    args: list = [session_id]
    if draft_ids is not None:
        if not draft_ids:
            return
        only = f"AND d.id IN ({','.join('?' * len(draft_ids))}) "
        args += draft_ids
    rows = await db.fetchall(
        "SELECT d.id, d.homebox_id, s.collection_id, l.id AS label_id, l.state AS label_state "
        "FROM drafts d JOIN sessions s ON s.id = d.session_id "
        "LEFT JOIN labels l ON l.draft_id = d.id "
        f"WHERE d.session_id = ? {only}AND {SAVED} AND d.asset_id IS NULL "
        "AND d.homebox_id IS NOT NULL AND (l.id IS NULL OR l.state IN ('waiting', 'ready')) "
        f"ORDER BY d.created_at, d.id LIMIT {MAX_READS}",
        tuple(args),
    )
    if not rows:
        return
    budget = ASSET_BUDGET_S
    end = time.monotonic() + budget
    upgrade: list[str] = []
    try:
        async with asyncio.timeout(budget):
            client = await state.memberships.client(user, rows[0]["collection_id"])
        for row in rows:
            left = end - time.monotonic()
            if left <= 0:
                break
            try:
                async with asyncio.timeout(left):
                    item = await client.item(row["homebox_id"])
            except HomeboxNotFound:
                item = {}  # gone from Homebox: nothing to look up again
            except (HomeboxUnavailable, HomeboxUnauthorized, HomeboxForbidden, TimeoutError):
                log.warning("Homebox did not answer; asset ids are read next time")
                break
            except Exception:
                log.warning("could not read an item's asset id; a label falls back", exc_info=True)
                continue
            asset = asset_of(item) or ""
            await db.execute(
                "UPDATE drafts SET asset_id = ? WHERE id = ? AND asset_id IS NULL",
                (asset, row["id"]),
            )
            if asset and row["label_state"] == "ready":
                upgrade.append(row["label_id"])
    except Exception:
        log.warning("could not read asset ids", exc_info=True)
    stale = [r for r in [await find_label(db, i) for i in upgrade] if r is not None]
    await refit_stale(
        state, [r for r in stale if '"id_tag"' in (r.choice or "")], budget_s=ASSET_BUDGET_S
    )
