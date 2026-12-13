"""Chat: a private conversation about one collection's items, one question at a time.

A chat belongs to its owner alone: everyone else, an admin too, gets 404, and so does an owner who
is no longer a member. Asking reads from Homebox and from the AI; nothing is written to Homebox.
A change the person asks for becomes a tidy they approve."""

import asyncio
import json
import sqlite3
import uuid
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Request, Response

from whatsit.ai.types import AiError
from whatsit.auth import CurrentUser
from whatsit.chat.propose import Prepared, opened_elsewhere, prepare
from whatsit.chat.reads import Reads
from whatsit.chat.run import ask, parts, spoken
from whatsit.chat.schema import HISTORY, MAX_MESSAGES
from whatsit.chat.store import NOT_FOUND, new_chat, own_chat
from whatsit.db import utcnow
from whatsit.errors import ApiError
from whatsit.homebox_client import HomeboxError
from whatsit.recognise.rules import clean_text
from whatsit.recognise.tags import tags_for
from whatsit.schemas import (
    Chat,
    ChatMessage,
    ChatSummary,
    Cited,
    MessageIn,
    Part,
    Proposal,
    User,
)
from whatsit.spending import Paused
from whatsit.tidy.view import tidy_view

router = APIRouter(prefix="/api/v1")

CHAT_SECONDS = 90
TITLE_CHARS = 60
Cid = Annotated[UUID, Path()]
ChatId = Annotated[UUID, Path()]


async def _message(state: Any, user: User, row: Any) -> ChatMessage:
    proposal = None
    if row["tidy_id"]:
        try:
            shown = await tidy_view(state, user, row["tidy_id"])
            skipped = json.loads(row["skipped"] or "[]")
            proposal = Proposal(tidy_id=shown.id, items=shown.items, skipped=skipped)
        except ApiError:
            proposal = None  # the tidy is gone or no longer readable: the words stay
    pieces = json.loads(row["parts"]) if row["parts"] else [{"text": row["text"]}]
    return ChatMessage(
        id=row["id"],
        role=row["role"],
        text=row["text"],
        parts=[Part(**p) for p in pieces],
        cited=[Cited(**c) for c in json.loads(row["cited"] or "[]")],
        proposal=proposal,
        created_at=row["created_at"],
    )


async def _messages(state: Any, user: User, chat_id: str) -> list[ChatMessage]:
    found = await state.db.fetchall(
        "SELECT * FROM chat_messages WHERE chat_id = ? ORDER BY position", (chat_id,)
    )
    return [await _message(state, user, r) for r in found]


@router.post("/collections/{cid}/chats", status_code=201)
async def create_route(cid: Cid, request: Request, user: CurrentUser) -> Chat:
    state = request.app.state
    await state.memberships.require(user, str(cid))
    chat_id = await new_chat(state.db, user, str(cid))
    return await _chat(state, user, await own_chat(state.db, user, chat_id, state.memberships))


@router.get("/collections/{cid}/chats")
async def list_route(cid: Cid, request: Request, user: CurrentUser) -> list[ChatSummary]:
    state = request.app.state
    await state.memberships.require(user, str(cid))
    found = await state.db.fetchall(
        "SELECT c.*, (SELECT COUNT(*) FROM chat_messages m WHERE m.chat_id = c.id) AS count "
        "FROM chats c WHERE c.user_id = ? AND c.collection_id = ? "
        "ORDER BY c.touched_at DESC, c.id",
        (user.id, str(cid)),
    )
    return [
        ChatSummary(
            id=r["id"],
            collection_id=r["collection_id"],
            created_at=r["created_at"],
            title=r["title"],
            count=r["count"],
            touched_at=r["touched_at"],
        )
        for r in found
    ]


async def _chat(state: Any, user: User, row: Any) -> Chat:
    return Chat(
        id=row["id"],
        collection_id=row["collection_id"],
        created_at=row["created_at"],
        messages=await _messages(state, user, row["id"]),
    )


@router.get("/chats/{chat_id}")
async def get_route(chat_id: ChatId, request: Request, user: CurrentUser) -> Chat:
    state = request.app.state
    return await _chat(state, user, await own_chat(state.db, user, str(chat_id), state.memberships))


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_route(chat_id: ChatId, request: Request, user: CurrentUser) -> Response:
    """Delete the chat and what was said. Its tidies stay: suggestions not yet decided are put
    aside, and what was already saved is left exactly as it is."""
    state = request.app.state
    chat = await own_chat(state.db, user, str(chat_id), state.memberships)
    if user.id in state.chatting:
        raise ApiError(409, "chatting", "Wait for the answer before deleting this chat.")
    cid = chat["id"]
    now = utcnow()
    await state.db.execute_atomic(
        [
            (
                "UPDATE tidy_items SET state = 'dismissed', revision = revision + 1 "
                "WHERE tidy_id IN (SELECT id FROM tidies WHERE chat_id = ?) "
                "AND state IN ('queued', 'ready', 'none', 'failed') "
                "AND (before IS NULL OR json_extract(before, '$.intended') IS NULL)",
                (cid,),
            ),
            ("UPDATE tidies SET chat_id = NULL, touched_at = ? WHERE chat_id = ?", (now, cid)),
            ("DELETE FROM chat_messages WHERE chat_id = ?", (cid,)),
            ("DELETE FROM chats WHERE id = ?", (cid,)),
        ]
    )
    return Response(status_code=204)


def _paused(state: Any, reason: str, message: str | None = None) -> ApiError:
    return ApiError(409, "ai_paused", message or state.jobs.message(reason))


async def _same_request(
    state: Any, user: User, chat_id: str, request_id: str
) -> ChatMessage | None:
    row = await state.db.fetchone(
        "SELECT * FROM chat_messages WHERE chat_id = ? AND request_id = ?", (chat_id, request_id)
    )
    return await _message(state, user, row) if row else None


def _skip_note(names: list[str]) -> str:
    shown = ", ".join(names)
    return f"I left out {shown}: already in another tidy you have open."


async def send(state: Any, user: User, chat_id: str, body: MessageIn) -> ChatMessage:
    chat = await own_chat(state.db, user, chat_id, state.memberships)
    if (done := await _same_request(state, user, chat_id, body.request_id)) is not None:
        return done
    text = clean_text(body.text, 500)
    if not text:
        raise ApiError(422, "validation_error", "Write a question first.")
    pause = state.jobs.find_gate()
    if pause is not None:
        raise _paused(state, pause.reason, pause.message)
    if user.id in state.chatting:
        raise ApiError(409, "chatting", "Already answering a question.")
    state.chatting.add(user.id)
    fp = state.jobs.fingerprint()  # what this answer is made under
    cid = chat["collection_id"]
    try:
        prior = await state.db.fetchall(
            "SELECT role, text, parts, cited FROM chat_messages WHERE chat_id = ? "
            "ORDER BY position",
            (chat_id,),
        )
        if len(prior) >= MAX_MESSAGES:
            raise ApiError(409, "chat_full", "This chat is full. Start a new one.")
        history = [(r["role"], _spoken(r)) for r in prior[-HISTORY:]]
        collection = await state.memberships.require(user, cid)
        try:
            async with asyncio.timeout(CHAT_SECONDS):
                client = await state.memberships.client(user, cid)
                tree = await client.places()
                tags = await tags_for(state, user, cid)
                answer, ledger = await ask(
                    state, user, Reads(client, tree, tags), text, history, collection.name
                )
                homebox_url = state.settings.get().homebox_url
                pieces, cited = parts(
                    answer.text, answer.cites, ledger, tree=tree, homebox_url=homebox_url
                )
                made = Prepared(None, [], [])
                if answer.proposal is not None:
                    made = await prepare(state, user, chat, answer.proposal, ledger, text)
                skipped = made.skipped
                reply = answer.text
                if made.tid is None and skipped:
                    note = _skip_note(skipped)
                    reply = f"{reply} {note}"
                    pieces.append(Part(text=f" {note}"))
        except TimeoutError:
            raise ApiError(504, "chat_slow", "That took too long. Try again.") from None
        except Paused as stop:
            state.jobs.paused_outside(stop.reason, fp)
            raise _paused(state, stop.reason) from None
        except AiError as exc:
            reached = "AI couldn't be reached. Try again in a moment."
            message = reached if exc.kind in ("connection", "rate_limit") else "AI couldn't answer."
            raise ApiError(502, "ai_failed", message) from None
        except HomeboxError as exc:
            raise await state.memberships.translate(user, cid, exc) from None
        out = await _store(state, user, chat, text, body.request_id, reply, pieces, cited, made)
        state.jobs.answered(fp)
        return out
    finally:
        state.chatting.discard(user.id)


def _spoken(row) -> str:
    pieces = [Part(**p) for p in json.loads(row["parts"])] if row["parts"] else None
    return spoken(row["text"], pieces, [Cited(**c) for c in json.loads(row["cited"] or "[]")])


async def _store(state, user, chat, text, request_id, reply, pieces, cited, made):
    """Both messages, the title and the touch in one go: a stop before this leaves nothing."""
    chat_id, now = chat["id"], utcnow()
    first = await state.db.fetchone(
        "SELECT COUNT(*) AS n FROM chat_messages WHERE chat_id = ?", (chat_id,)
    )
    position, answer_id = first["n"], str(uuid.uuid4())
    for attempt in (made.statements, []):
        try:
            await _write(state, chat_id, now, position, answer_id, text, request_id, reply,
                         pieces, cited, made, attempt)  # fmt: skip
            break
        except sqlite3.IntegrityError:
            if await state.db.fetchone("SELECT 1 FROM chats WHERE id = ?", (chat_id,)) is None:
                raise NOT_FOUND from None  # deleted while it was thinking
            if (done := await _same_request(state, user, chat_id, request_id)) is not None:
                return done
            if not attempt:
                raise  # an item was opened elsewhere meanwhile: retried without the tidy
            left = await opened_elsewhere(state, user, chat["collection_id"], made)
            skipped = [*made.skipped, *left]
            if left:
                note = _skip_note(left)
                reply = f"{reply} {note}"
                pieces = [*pieces, Part(text=f" {note}")]
            made = Prepared(None, [], skipped)
    row = await state.db.fetchone("SELECT * FROM chat_messages WHERE id = ?", (answer_id,))
    if row is None:
        raise NOT_FOUND  # the chat was deleted: nothing, tidy included, was stored
    return await _message(state, user, row)


async def _write(state, chat_id, now, position, answer_id, text, request_id, reply, pieces, cited,
                 made, tidy):  # fmt: skip
    """Both messages, the tidy and the touch in one transaction. Every insert is guarded by the
    chat still existing, so a chat deleted meanwhile stores nothing."""
    alive = "WHERE EXISTS (SELECT 1 FROM chats WHERE id = ?)"
    await state.db.execute_atomic(
        [
            *tidy,
            (
                "INSERT INTO chat_messages (id, chat_id, position, role, text, created_at) "
                f"SELECT ?, ?, ?, 'person', ?, ? {alive}",
                (str(uuid.uuid4()), chat_id, position, text, now, chat_id),
            ),
            (
                "INSERT INTO chat_messages (id, chat_id, position, role, text, parts, cited, "
                "tidy_id, skipped, request_id, created_at) "
                f"SELECT ?, ?, ?, 'whatsit', ?, ?, ?, ?, ?, ?, ? {alive}",
                (
                    answer_id,
                    chat_id,
                    position + 1,
                    reply,
                    json.dumps([p.model_dump(exclude_none=True) for p in pieces]),
                    json.dumps([c.model_dump() for c in cited]),
                    made.tid if tidy else None,
                    json.dumps(made.skipped),
                    request_id,
                    now,
                    chat_id,
                ),
            ),
            (
                "UPDATE chats SET touched_at = ?, "
                "title = CASE WHEN title = '' THEN ? ELSE title END WHERE id = ?",
                (now, clean_text(text, TITLE_CHARS), chat_id),
            ),
        ]
    )


@router.post("/chats/{chat_id}/messages")
async def send_route(
    chat_id: ChatId, body: MessageIn, request: Request, user: CurrentUser
) -> ChatMessage:
    return await send(request.app.state, user, str(chat_id), body)
