"""The asset id of an item that was in Homebox before Whatsit saw it.

Only reads Homebox (one item at a time) and notes the answer on the draft. Nothing is written to
Homebox from here.
"""

import logging

from whatsit.labels.design import SAVED
from whatsit.saving import asset_of
from whatsit.schemas import User

log = logging.getLogger(__name__)

MAX_READS = 50


async def fill_asset_ids(
    state, user: User, session_id: str, draft_ids: list[str] | None = None
) -> None:
    """Look up the asset id of saved items that have none noted and no designed label. `""` means
    "looked, none". A failed read is logged and tried again next time."""
    db = state.db
    only = ""
    args: list = [session_id]
    if draft_ids is not None:
        if not draft_ids:
            return
        only = f"AND d.id IN ({','.join('?' * len(draft_ids))}) "
        args += draft_ids
    rows = await db.fetchall(
        "SELECT d.id, d.homebox_id, s.collection_id FROM drafts d "
        "JOIN sessions s ON s.id = d.session_id LEFT JOIN labels l ON l.draft_id = d.id "
        f"WHERE d.session_id = ? {only}AND {SAVED} AND d.asset_id IS NULL "
        "AND d.homebox_id IS NOT NULL AND (l.id IS NULL OR l.state = 'waiting') "
        f"ORDER BY d.created_at, d.id LIMIT {MAX_READS}",
        tuple(args),
    )
    if not rows:
        return
    try:
        client = await state.memberships.client(user, rows[0]["collection_id"])
    except Exception:
        log.warning("could not read asset ids: no Homebox client", exc_info=True)
        return
    for row in rows:
        try:
            item = await client.item(row["homebox_id"])
        except Exception:
            log.warning("could not read an item's asset id; a label falls back", exc_info=True)
            continue
        await db.execute(
            "UPDATE drafts SET asset_id = ? WHERE id = ? AND asset_id IS NULL",
            (asset_of(item) or "", row["id"]),
        )
