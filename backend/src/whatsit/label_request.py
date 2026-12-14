"""Asking for the label of a saved item. Imported by saving, so it reaches no AI, spending or
label module: the job queue and the AI are only used through the state it is handed."""

import logging
from typing import Any
from uuid import uuid4

from whatsit.db import Database, utcnow
from whatsit.errors import ApiError

log = logging.getLogger(__name__)

SAVED = "d.state = 'saved' AND d.undone_at IS NULL"


async def want_label(db: Database, jobs: Any, draft: Any, person_id: int) -> None:
    """A row for one saved item, if it has none: a design job for an item Whatsit made, a `waiting`
    row (unticked, no job) for one that was there already. `draft` has id, session_id, group_id
    and target_id. Safe to call twice, or at the same moment as `want_labels`."""
    targeted = draft["target_id"] is not None
    made = await db.fetchone(
        "INSERT INTO labels (id, draft_id, session_id, state, picked, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (draft_id) DO NOTHING RETURNING id",
        (
            str(uuid4()),
            draft["id"],
            draft["session_id"],
            "waiting" if targeted else "designing",
            0 if targeted else 1,
            utcnow(),
        ),
    )
    if made is not None and not targeted:
        await _queue(jobs, draft["id"], draft["group_id"], 1, None, person_id)


async def label_on_save(state, draft_id: str) -> None:
    """Called when a draft has just been saved: its label is designed without opening Labels. Does
    nothing when the label maker or the AI is not set up. No network call, and it never raises: a
    label problem must not fail or delay a save (Labels catches up later)."""
    try:
        settings = getattr(state, "settings", None)
        jobs = getattr(state, "jobs", None)
        if settings is None or jobs is None:
            return
        values = settings.get()
        if not (values.labelmaker_url and values.labelmaker_key and values.homebox_url):
            return
        state.ai.provider()
        draft = await state.db.fetchone(
            "SELECT d.id, d.session_id, d.group_id, d.target_id, d.approved_by FROM drafts d "
            "LEFT JOIN photos p ON p.id = d.photo_id "
            f"WHERE d.id = ? AND {SAVED} AND (p.id IS NULL OR p.deleted_at IS NULL)",
            (draft_id,),
        )
        if draft is None or (draft["approved_by"] is None and draft["target_id"] is None):
            return
        await want_label(state.db, jobs, draft, draft["approved_by"])
    except Exception as exc:
        log.warning("could not ask for a label: %s", type(exc).__name__)


async def _queue(jobs, draft_id, group_id, revision, words, person_id) -> None:
    try:
        await jobs.queue_label(draft_id, group_id, revision, words, person_id)
    except ApiError:  # one is live already: it will do
        pass
