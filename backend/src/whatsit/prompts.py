"""The editable text of each AI task, its history, and the fixed part that is always sent last.

An edit changes only the words before the fence. The rules, the answer format and the lists stay
in code (each task's `fixed`), are never formatted with edited text, and win by position and by
the checks the code runs on every answer."""

import asyncio
import hashlib
import unicodedata
from dataclasses import dataclass

from whatsit.chat import prompt as chat
from whatsit.compose import FENCE, compose, custom_block, mentions_fence, rules_block
from whatsit.db import Database, utcnow
from whatsit.documents import prompt as documents
from whatsit.errors import ApiError
from whatsit.find import prompt as find
from whatsit.labels import prompt as labels
from whatsit.recognise import prompt as recognise
from whatsit.schemas import PromptName, PromptVersionOut, PromptView, TryInput
from whatsit.tidy import prompt as tidy

__all__ = [
    "FENCE",
    "MAX_PROMPT",
    "TASKS",
    "PromptStore",
    "TaskPrompt",
    "compose",
    "custom_block",
    "default_hash",
    "rules_block",
]

MAX_PROMPT = 4000
KEPT = 50  # versions kept for each prompt


@dataclass(frozen=True)
class TaskPrompt:
    name: PromptName
    title: str
    default: str
    fixed: str  # what is sent after the fence, data shown as a placeholder
    try_input: TryInput


def _task(name, title, default, fixed, try_input) -> tuple[str, TaskPrompt]:
    return name, TaskPrompt(name, title, default, fixed, try_input)


TASKS: dict[PromptName, TaskPrompt] = dict(
    [
        _task(
            "recognise", "Read a photo", recognise.TASK,
            f"{recognise.RULES}\n{recognise.NEW_TAGS}", "photo_collection",
        ),
        _task(
            "correct", "Correct a reading", recognise.CORRECTION,
            f"{recognise.CORRECTION_FIXED}\n\n{recognise.RULES}\n{recognise.NEW_TAGS}",
            "photo_words",
        ),
        _task(
            "label", "Design a label", labels.TASK,
            f"{labels.TAPE.format(tape='‹your tape width›')}\n{labels.RULES}", "item",
        ),
        _task("match", "Match a document", documents.TASK, documents.RULES, "document"),
        _task("find_look", "Find: look at the photo", find.LOOK_TASK, find.RULES, "photo"),
        _task(
            "find_rank", "Find: pick the items", find.RANK_TASK, find.RULES, "photo_collection"
        ),
        _task("tidy", "Tidy an item", tidy.TASK, tidy.RULES, "item"),
        _task("chat", "Ask about items", chat.TASK, chat.RULES, "question"),
    ]
)  # fmt: skip


def default_hash(name: PromptName) -> str:
    """Names the built-in default, so a later change to it can be noticed."""
    return hashlib.sha256(TASKS[name].default.encode()).hexdigest()[:16]


def clean(text: str) -> str:
    """No control or invisible formatting characters; new lines stay; trimmed."""
    out = []
    for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
        kind = unicodedata.category(ch)
        if ch == "\n":
            out.append(ch)
        elif ch == "\t" or kind in ("Zl", "Zp", "Zs"):
            out.append(" ")
        elif kind not in ("Cc", "Cf"):
            out.append(ch)
    return "".join(out).strip()


def changed() -> ApiError:
    return ApiError(409, "prompt_changed", "Someone changed this prompt. Reload it and try again.")


@dataclass
class _Row:
    text: str | None
    version: int
    based_on: str


class PromptStore:
    """What each prompt says now. Reads are in memory; every change is written first."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._rows: dict[str, _Row] = {}
        self._history: dict[str, list[PromptVersionOut]] = {}
        self._lock = asyncio.Lock()

    @classmethod
    async def load(cls, db: Database) -> "PromptStore":
        store = cls(db)
        for r in await db.fetchall("SELECT name, text, version, based_on FROM prompts"):
            if r["name"] in TASKS:
                store._rows[r["name"]] = _Row(r["text"], r["version"], r["based_on"])
        rows = await db.fetchall(
            "SELECT v.id, v.name, v.text, v.note, v.created_at, u.name AS who "
            "FROM prompt_versions v "
            "LEFT JOIN users u ON u.id = v.user_id ORDER BY v.id DESC"
        )
        for r in rows:
            if r["name"] in TASKS:
                store._history.setdefault(r["name"], []).append(
                    PromptVersionOut(
                        id=r["id"],
                        text=r["text"],
                        note=r["note"],
                        saved_by=r["who"],
                        saved_at=r["created_at"],
                    )
                )
        return store

    def _row(self, name: PromptName) -> _Row:
        return self._rows.get(name) or _Row(None, 0, default_hash(name))

    def text(self, name: PromptName) -> str:
        """The saved words, or the default for none or a blank."""
        saved = self._row(name).text
        return saved if saved is not None and saved.strip() else TASKS[name].default

    def view(self, name: PromptName) -> PromptView:
        task, row = TASKS[name], self._row(name)
        edited = row.text is not None and bool(row.text.strip())
        return PromptView(
            name=name,
            title=task.title,
            text=self.text(name),
            default_text=task.default,
            fixed=task.fixed,
            edited=edited,
            version=row.version,
            default_improved=edited and row.based_on != default_hash(name),
            try_input=task.try_input,
        )

    def history(self, name: PromptName) -> list[PromptVersionOut]:
        """Newest first, at most 50."""
        return list(self._history.get(name, []))

    @staticmethod
    def _validate(text: str) -> str:
        """The one check for text going in, new or restored: cleaned, not blank, no fence, short."""
        text = clean(text)
        if not text:
            raise ApiError(
                422, "prompt_blank", "A prompt can't be empty. Use Reset to default instead."
            )
        if mentions_fence(text):
            raise ApiError(
                422,
                "prompt_fence",
                "The line that marks where the fixed rules begin can't be in a prompt.",
            )
        if len(text) > MAX_PROMPT:
            raise ApiError(
                422, "prompt_too_long", f"A prompt can be at most {MAX_PROMPT} characters."
            )
        return text

    async def save(self, name: PromptName, text: str, version: int, user_id: int | None):
        await self._write(name, self._validate(text), version, user_id, note="edited")
        return self.view(name)

    async def reset(self, name: PromptName, version: int, user_id: int | None):
        await self._write(name, None, version, user_id, note="reset")
        return self.view(name)

    async def restore(self, name: PromptName, vid: int, version: int, user_id: int | None):
        """An earlier text becomes the newest one; the history keeps both."""
        old = next((h for h in self._history.get(name, []) if h.id == vid), None)
        if old is None:
            raise ApiError(404, "prompt_version", "That version is not in the history.")
        await self._write(name, self._validate(old.text), version, user_id, note="restored")
        return self.view(name)

    async def keep(self, name: PromptName, version: int, user_id: int | None):
        """Keep the saved text as it is and stop saying the default has changed."""
        row = self._row(name)
        await self._write(name, row.text, version, user_id, note="kept")
        return self.view(name)

    async def _write(self, name, text, version, user_id, *, note: str | None = None) -> None:
        async with self._lock:
            row = self._row(name)
            if version != row.version:
                raise changed()
            now, based_on, new = utcnow(), default_hash(name), row.version + 1
            statements = [
                (
                    "INSERT INTO prompts (name, text, version, based_on, updated_by, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET text = ?, "
                    "version = ?, based_on = ?, updated_by = ?, updated_at = ?",
                    (name, text, new, based_on, user_id, now, text, new, based_on, user_id, now),
                )
            ]
            shown = text if text is not None else TASKS[name].default
            if note:
                statements += [
                    (
                        "INSERT INTO prompt_versions "
                        "(name, text, based_on, note, user_id, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (name, shown, based_on, note, user_id, now),
                    ),
                    (
                        "DELETE FROM prompt_versions WHERE name = ? AND id NOT IN "
                        "(SELECT id FROM prompt_versions WHERE name = ? ORDER BY id DESC LIMIT ?)",
                        (name, name, KEPT),
                    ),
                ]
            await self._db.execute_atomic(statements)
            self._rows[name] = _Row(text, new, based_on)
            if note:
                made = await self._db.fetchone(
                    "SELECT v.id, u.name AS who FROM prompt_versions v "
                    "LEFT JOIN users u ON u.id = v.user_id "
                    "WHERE v.name = ? ORDER BY v.id DESC LIMIT 1",
                    (name,),
                )
                kept = [
                    PromptVersionOut(
                        id=made["id"], text=shown, note=note, saved_by=made["who"], saved_at=now
                    ),
                    *self._history.get(name, []),
                ]
                self._history[name] = kept[:KEPT]
