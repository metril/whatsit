"""Auto-save: sure drafts go to Homebox without a click, while a person has it switched on.

The only place a draft is approved without a person pressing approve. It reads Homebox through the
Checker and the Saver; it never writes to it. The Saver asks again before it makes anything.
"""

from whatsit.auth import User
from whatsit.db import Database
from whatsit.drafts import _approved
from whatsit.errors import ApiError
from whatsit.saving import AUTO
from whatsit.schemas import Session
from whatsit.sessions import (
    SessionRow,
    find_draft,
    find_session,
    may_auto_save,
    session_view,
)
from whatsit.users import get_user

__all__ = ["consider", "may_auto_save", "set_auto_save"]


async def consider(state, draft_id: str) -> bool:
    """Approve the draft for whoever switched auto-save on and start saving it, if it may go.
    Called when a duplicate check has just been written; never raises for a draft that moved on."""
    draft = await find_draft(state.db, draft_id)
    if draft is None or draft.state != "ready":
        return False
    session = await find_session(state.db, draft.session_id)
    if session is None or session.auto_save_by is None or not may_auto_save(session, draft):
        return False
    user = await get_user(state.db, session.auto_save_by)
    if user is None:
        return False
    try:
        await _approved(state.db, draft, draft.revision, user, AUTO)
    except ApiError:
        return False  # changed, moved or taken since it was read
    saver = getattr(state, "saver", None)
    if saver is not None:
        await saver.claim(draft_id)
    return True


async def set_auto_save(
    db: Database, memberships, session: SessionRow, on: bool, user: User, *, now: str
) -> Session:
    """Switch on with the person's own working key (refused otherwise), or off. Switching on
    approves nothing that was read before `now`; switching off is picked up by the Saver."""
    if on:
        await memberships.client(user, session.collection_id)
        if session.auto_save_by != user.id:
            await db.execute(
                "UPDATE sessions SET auto_save_by = ?, auto_save_at = ? WHERE id = ?",
                (user.id, now, session.id),
            )
    else:
        await db.execute(
            "UPDATE sessions SET auto_save_by = NULL, auto_save_at = NULL WHERE id = ?",
            (session.id,),
        )
    fresh = await find_session(db, session.id)
    assert fresh is not None
    return await session_view(db, fresh)
