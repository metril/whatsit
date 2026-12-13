"""Try it: a draft prompt runs beside the current one, on one thing the admin gives.

Reads only, and forgets. Nothing here writes to Homebox, Paperless or the database (besides the
spending rows every AI call leaves, named "try"), and it imports nothing from saving, undo, the
tidy or document savers, or printing. Both sides go through the task's own builder and clean-up;
the admin's draft is only ever the words before the fence."""

import asyncio
from dataclasses import dataclass
from typing import Any

from whatsit.ai.client import Ai
from whatsit.ai.types import AiError
from whatsit.chat.reads import Reads
from whatsit.chat.run import first_step
from whatsit.documents.prompt import match_prompt
from whatsit.documents.schema import MatchResult
from whatsit.documents.shortlist import shortlist
from whatsit.errors import ApiError
from whatsit.find.photo import ai_image, view_jpeg
from whatsit.find.prompt import look_prompt, rank_prompt
from whatsit.find.schema import Look, Rank
from whatsit.find.shortlist import find_tokens, suspects
from whatsit.homebox_client import HomeboxClient, HomeboxError, HomeboxNotFound
from whatsit.labels.build import kinds_for
from whatsit.labels.design import facts_of_item
from whatsit.labels.prompt import label_prompt
from whatsit.labels.schema import LabelChoice
from whatsit.paperless_client import Paperless, PaperlessError, PaperlessGone, PaperlessRefused
from whatsit.recognise import read_pairs
from whatsit.recognise.correct import correct
from whatsit.recognise.rules import clean_text
from whatsit.recognise.schema import Item
from whatsit.schemas import PromptName, Tag, Tape, TryOut, TryRow, TryRows, User
from whatsit.spending import Paused
from whatsit.tidy.prompt import flatten, tidy_prompt
from whatsit.tidy.schema import TidyResult
from whatsit.tidy.suggest import clean as tidy_clean

NOT_FORMAT = "The AI's answer didn't fit the format."
NEEDS: dict[str, tuple[str, ...]] = {
    "recognise": ("photo", "collection_id"),
    "correct": ("photo", "words"),
    "label": ("collection_id", "item_id"),
    "match": ("collection_id", "document_id"),
    "find_look": ("photo",),
    "find_rank": ("photo", "collection_id"),
    "tidy": ("collection_id", "item_id"),
    "chat": ("collection_id", "question"),
}
TIDY_LABELS = {"name": "Name", "description": "Description", "manufacturer": "Maker",
               "model_number": "Model", "notes": "Notes"}  # fmt: skip
OFFERED = {"homebox_asset", "homebox_location", "text"}  # what a label maker can print


@dataclass(frozen=True)
class TryInput:
    photo: bytes | None = None
    words: str | None = None
    collection_id: str | None = None
    document_id: str | None = None
    item_id: str | None = None
    question: str | None = None


class Side:
    """The AI as one side of the try sees it: the same `Ai`, with the draft in place of one task's
    words, and every call counted as "try"."""

    def __init__(self, ai: Ai, name: PromptName, text: str | None) -> None:
        self._ai, self._name, self._text = ai, name, text

    def provider(self):
        return self._ai.provider()

    def field_rules(self):
        return self._ai.field_rules()

    def instructions(self, name: PromptName) -> str:
        return self._text if name == self._name and self._text else self._ai.instructions(name)

    async def generate(self, task, *args, **kwargs):
        return await self._ai.generate("try", *args, **kwargs)


class _State:
    """The app's state with this side's AI in place."""

    def __init__(self, state: Any, ai: Side) -> None:
        self._state, self.ai = state, ai

    def __getattr__(self, name: str):
        return getattr(self._state, name)


def _row(label: str, value: object) -> TryRow | None:
    text = clean_text(str(value), 400) if value is not None else ""
    return TryRow(label=label, value=text) if text else None


def _rows(*pairs: tuple[str, object]) -> list[TryRow]:
    return [r for label, value in pairs if (r := _row(label, value)) is not None]


def _items(items: list[Item]) -> list[TryRow]:
    rows: list[TryRow] = []
    for n, item in enumerate(items, 1):
        pre = f"Item {n}: " if len(items) > 1 else ""
        pairs = [
            ("Name", item.name), ("Description", item.description), ("Maker", item.manufacturer),
            ("Model", item.model_number), ("Serial number", item.serial_number),
            ("Size", item.size), ("Quantity", item.quantity),
            ("Tags", ", ".join(t.name for t in item.tags)),
            ("New tags", ", ".join(item.new_tags)), ("Notes", item.notes),
            *((k, v) for k, v in item.custom.items()),
            ("Needs checking", "; ".join(item.checks)),
        ]  # fmt: skip
        rows += _rows(*((pre + label, value) for label, value in pairs))
    return rows or _rows(("Result", "Nothing was found in the photo."))


def _as_draft(item: Item) -> dict:
    """The fields of a reading, as a correction is given them."""
    return {
        "name": item.name, "description": item.description, "manufacturer": item.manufacturer,
        "model_number": item.model_number, "serial_number": item.serial_number,
        "size": item.size, "quantity": item.quantity, "notes": item.notes,
        "tags": [{"id": t.id, "name": t.name} for t in item.tags], "new_tags": item.new_tags,
        **({"custom": item.custom} if item.custom else {}),
    }  # fmt: skip


def _need(name: str, inp: TryInput) -> None:
    for field in NEEDS[name]:
        value = getattr(inp, field)
        if not value or (isinstance(value, str) and not value.strip()):
            raise ApiError(422, "try_input", "Give the example this prompt needs first.")
    doc = inp.document_id
    if doc is not None and not (doc.isascii() and doc.isdigit() and len(doc) <= 12):
        raise ApiError(422, "try_input", "Give the example this prompt needs first.")


def _says(state: Any, exc: BaseException) -> str:
    if isinstance(exc, AiError):
        return NOT_FORMAT if exc.kind == "invalid_response" else str(exc)
    if isinstance(exc, Paused):
        return state.jobs.message(exc.reason)
    if isinstance(exc, HomeboxError):
        return "Homebox couldn't be read just now."
    raise exc


class Ctx:
    """What both sides share: the person, the example, and what was read for it, once."""

    def __init__(self, state: Any, user: User, name: PromptName, inp: TryInput) -> None:
        self.state, self.user, self.name, self.inp = state, user, name, inp
        self.client: HomeboxClient | None = None
        self.collection = ""
        self.item: dict = {}
        self.tags: list[Tag] | None = None
        self.view: bytes | None = None

    def side(self, text: str | None) -> Side:
        return Side(self.state.ai, self.name, text)

    async def homebox(self) -> HomeboxClient:
        """A client for a collection this person belongs to; 404 for any other."""
        if self.client is not None:
            return self.client
        cid = self.inp.collection_id or ""
        found = await self.state.memberships.require(self.user, cid)
        self.collection = found.name
        self.client = await self.state.memberships.client(self.user, cid)
        return self.client

    async def read(self, work):
        try:
            return await work
        except HomeboxError as exc:
            cid = self.inp.collection_id or ""
            raise await self.state.memberships.translate(self.user, cid, exc) from None

    async def load_item(self) -> dict:
        client = await self.homebox()
        try:
            self.item = await client.item(self.inp.item_id or "")
        except (HomeboxNotFound, ValueError):
            raise ApiError(404, "item_not_found", "That item isn't in this collection.") from None
        except HomeboxError as exc:
            raise await self.state.memberships.translate(
                self.user, self.inp.collection_id or "", exc
            ) from None
        return self.item

    async def load_tags(self) -> list[Tag] | None:
        """The collection's tags as the AI would be given them (none if that is switched off).
        Read from Homebox; the saved copy is not touched."""
        if not self.state.settings.get().ai_send_tags:
            return None
        client = await self.homebox()
        found = await self.read(client.tags())
        return sorted(found, key=lambda t: (t.name.casefold(), t.id))[:200]


async def _both(ctx: Ctx, draft: str, flow) -> TryOut:
    """The flow on the current words and on the draft, together."""
    cur, new = await asyncio.gather(
        flow(ctx.side(None)), flow(ctx.side(draft)), return_exceptions=True
    )
    if isinstance(cur, Paused) and isinstance(new, Paused):
        raise cur  # nothing ran: the route says so
    for side in (cur, new):
        if isinstance(side, asyncio.CancelledError):
            raise side
    out = [
        TryRows(rows=[], error=_says(ctx.state, s)) if isinstance(s, BaseException)
        else TryRows(rows=s, error=None)
        for s in (cur, new)
    ]  # fmt: skip
    return TryOut(current=out[0], draft=out[1])


def _same(ctx: Ctx, error: BaseException) -> TryOut:
    rows = TryRows(rows=[], error=_says(ctx.state, error))
    return TryOut(current=rows, draft=rows.model_copy())


# -- one flow for each task -------------------------------------------------------------------


async def _recognise(ctx: Ctx, draft: str) -> TryOut:
    ctx.view = await ctx.state.photos.thread(view_jpeg, ctx.inp.photo)
    ctx.tags = await ctx.load_tags()

    async def flow(side: Side) -> list[TryRow]:
        pairs = await read_pairs(
            side, [("try", ctx.view)], ctx.tags, person_id=ctx.user.id, group_id=None
        )
        return _items([item for _, item in pairs])

    return await _both(ctx, draft, flow)


async def _correct(ctx: Ctx, draft: str) -> TryOut:
    ctx.view = await ctx.state.photos.thread(view_jpeg, ctx.inp.photo)
    try:  # the first reading is shared: only the correction is tried
        first = await read_pairs(
            ctx.side(None), [("try", ctx.view)], None, person_id=ctx.user.id, group_id=None
        )
    except (AiError, Paused) as exc:
        return _same(ctx, exc)
    if not first:
        rows = TryRows(rows=_rows(("Result", "Nothing was read, so there is nothing to correct.")),
                       error=None)  # fmt: skip
        return TryOut(current=rows, draft=rows.model_copy())
    now = _as_draft(first[0][1])

    async def flow(side: Side) -> list[TryRow]:
        items = await correct(
            side, [("try", ctx.view)], None, now, ctx.inp.words or "",
            person_id=ctx.user.id, group_id=None,
        )  # fmt: skip
        return _items(items)

    return await _both(ctx, draft, flow)


async def _label(ctx: Ctx, draft: str) -> TryOut:
    facts = facts_of_item(await ctx.load_item())
    kinds = kinds_for(facts, OFFERED)
    tape = Tape.model_validate(ctx.state.settings.get().label_tape)

    async def flow(side: Side) -> list[TryRow]:
        prompt = label_prompt(facts, kinds, tape, None, None, text=side.instructions("label"))
        got = await side.generate(
            "try", [], prompt, LabelChoice, person_id=ctx.user.id, group_id=None
        )
        choice = got.value
        kind = choice.kind if choice.kind in kinds else kinds[0]
        shown = {"id_tag": "Item tag", "name_qr": "Name and QR code", "text": "Text only"}
        return _rows(
            ("Kind", shown[kind]), ("Name", clean_text(choice.name, 60)),
            ("Extra line", clean_text(choice.line, 80)),
            ("Place on the label", "Yes" if choice.show_place else "No"),
            ("QR code", "Yes" if choice.show_qr else "No"),
            ("Bold", "Yes" if choice.bold else "No"),
        )  # fmt: skip

    return await _both(ctx, draft, flow)


async def _document(ctx: Ctx):
    values = ctx.state.settings.get()
    row = await ctx.state.db.fetchone(
        "SELECT paperless_token AS token FROM users WHERE id = ?", (ctx.user.id,)
    )
    if not values.paperless_url or row is None or row["token"] is None:
        raise ApiError(422, "try_input", "Connect Paperless first.")
    mine = Paperless(values.paperless_url, ctx.state.box.decrypt(row["token"]))  # their own token
    try:
        return await mine.document(int(ctx.inp.document_id or 0))
    except PaperlessGone:
        raise ApiError(404, "document_not_found", "Paperless has no such document.") from None
    except PaperlessRefused:
        raise ApiError(409, "paperless_refused", "Paperless turned down your token.") from None
    except PaperlessError:
        raise ApiError(502, "paperless_unreachable", "Paperless couldn't be reached.") from None


async def _match(ctx: Ctx, draft: str) -> TryOut:
    client = await ctx.homebox()
    doc = await _document(ctx)
    candidates = await ctx.read(shortlist(client, doc))
    names = {c.ref: c.name for c in candidates}

    async def flow(side: Side) -> list[TryRow]:
        prompt = match_prompt(doc, candidates, side.instructions("match"))
        got = await side.generate(
            "try", [], prompt, MatchResult, person_id=ctx.user.id, group_id=None
        )
        result, rows = got.value, []
        rows += _rows(
            ("Kind", result.kind), ("Vendor", clean_text(result.vendor or "", 120)),
            ("Date", result.purchase_date), ("Warranty months", result.warranty_months),
        )  # fmt: skip
        for n, line in enumerate(result.lines, 1):
            rows += _rows((f"Line {n}", clean_text(line.text, 200)))
            matched = names.get(line.item or "")  # an unknown ref is no match
            rows += _rows((f"Matched item {n}", matched or "No match"))
        return rows or _rows(("Result", "Nothing was found in the document."))

    return await _both(ctx, draft, flow)


async def _find_look(ctx: Ctx, draft: str) -> TryOut:
    provider = ctx.state.ai.provider()
    image = await ctx.state.photos.thread(ai_image, ctx.inp.photo, provider)

    async def flow(side: Side) -> list[TryRow]:
        got = await side.generate(
            "try", [image], look_prompt(side.instructions("find_look")), Look,
            person_id=ctx.user.id, group_id=None, provider=provider,
        )  # fmt: skip
        look = got.value
        if look.nothing:
            return _rows(("Result", "Nothing here that could be found."))
        return _rows(
            ("Name", look.name), ("Maker", look.maker), ("Model", look.model),
            ("Text on it", ", ".join(look.text)), ("Described as", ", ".join(look.words)),
            ("Searched for", ", ".join(
                find_tokens(look.name, look.maker, look.model, look.text, look.words))),
        )  # fmt: skip

    return await _both(ctx, draft, flow)


async def _find_rank(ctx: Ctx, draft: str) -> TryOut:
    client = await ctx.homebox()
    provider = ctx.state.ai.provider()
    image = await ctx.state.photos.thread(ai_image, ctx.inp.photo, provider)
    shared = ctx.side(None)  # the look is shared: only the ranking is tried
    try:
        looked = await shared.generate(
            "try", [image], look_prompt(shared.instructions("find_look")), Look,
            person_id=ctx.user.id, group_id=None, provider=provider,
        )  # fmt: skip
    except (AiError, Paused) as exc:
        return _same(ctx, exc)
    look = looked.value
    tokens = find_tokens(look.name, look.maker, look.model, look.text, look.words)
    found = [] if look.nothing or not tokens else await ctx.read(suspects(client, tokens))
    if not found:
        rows = TryRows(rows=_rows(("Result", "No item to rank was found for this photo.")),
                       error=None)  # fmt: skip
        return TryOut(current=rows, draft=rows.model_copy())
    by_ref = {s.ref: s for s in found}

    async def flow(side: Side) -> list[TryRow]:
        got = await side.generate(
            "try", [], rank_prompt(look, found, side.instructions("find_rank")), Rank,
            person_id=ctx.user.id, group_id=None, provider=provider,
        )  # fmt: skip
        seen: set[str] = set()
        rows: list[TryRow] = []
        for p in got.value.picks:
            s = by_ref.get(p.item)
            if s is None or p.item in seen:  # unknown or repeated: nothing to take
                continue
            seen.add(p.item)
            where = " > ".join(s.place)
            rows += _rows(
                (f"Pick {len(seen)}", f"{s.name}" + (f", in {where}" if where else "")),
                (f"Why {len(seen)}", clean_text(p.reason, 160)),
            )
        return rows or _rows(("Result", "No item was picked."))

    return await _both(ctx, draft, flow)


async def _tidy(ctx: Ctx, draft: str) -> TryOut:
    client = await ctx.homebox()
    item = await ctx.load_item()
    tags = await ctx.load_tags()
    tree = await ctx.read(client.places())
    places = flatten(tree)
    paths = {p.id: " > ".join(p.path) for p in places}
    rules = ctx.state.ai.field_rules()

    async def flow(side: Side) -> list[TryRow]:
        prompt = tidy_prompt(item, tags, places, side.instructions("tidy"), rules)
        got = await side.generate(
            "try", [], prompt, TidyResult, person_id=ctx.user.id, group_id=None
        )
        left = tidy_clean(got.value, item, tags, places, False)
        rows = [
            r for field, label in TIDY_LABELS.items() if field in left["fields"]
            if (r := _row(label, left["fields"][field]["value"])) is not None
        ]  # fmt: skip
        rows += _rows(("Tags", ", ".join(t["name"] for t in left["tags"])))
        if left["place"]:
            rows += _rows(("Place", paths.get(left["place"]["id"], "")))
        return rows or _rows(("Result", "Nothing to change."))

    return await _both(ctx, draft, flow)


async def _chat(ctx: Ctx, draft: str) -> TryOut:
    client = await ctx.homebox()
    tree = await ctx.read(client.places())
    tags = await ctx.load_tags()
    reads = Reads(client, tree, tags)

    async def flow(side: Side) -> list[TryRow]:
        step = await first_step(
            _State(ctx.state, side), ctx.user, reads, ctx.inp.question or "",
            ctx.collection, side.instructions("chat"),
        )  # fmt: skip
        rows = _rows(
            *((f"Looks up {n}", f"{r.tool}: {r.arg}") for n, r in enumerate(step.reads, 1))
        )
        if step.answer is not None:
            rows += _rows(("Answer", clean_text(step.answer.text, 500)))
        return rows or _rows(("Result", "No answer and no lookups."))

    return await _both(ctx, draft, flow)


FLOWS = {
    "recognise": _recognise, "correct": _correct, "label": _label, "match": _match,
    "find_look": _find_look, "find_rank": _find_rank, "tidy": _tidy, "chat": _chat,
}  # fmt: skip


async def try_prompt(state: Any, user: User, name: PromptName, draft: str, inp: TryInput) -> TryOut:
    """Run `draft` and the current words on the same example. Raises `ApiError` (bad draft or
    example, a collection that isn't theirs) and `Paused` (nothing could run); an AI failure on
    one side is shown on that side."""
    text = state.ai.prompts._validate(draft)  # the same check as saving it
    _need(name, inp)
    return await FLOWS[name](Ctx(state, user, name, inp), text)
