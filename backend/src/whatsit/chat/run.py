"""Ask: at most three AI calls, at most 12 Homebox reads, and an answer whose cards are built here.

Reads only. Nothing in this package changes Homebox. The AI's words are checked against the schema;
a ref that was not read in this message is dropped; place paths and links come from Homebox and
from code, never from the AI. A proposal is data: it is kept only when the person's own question
asks for a change, and only for items read in this message."""

import re
from typing import Any

from whatsit.chat.prompt import chat_prompt, unmarked
from whatsit.chat.reads import Reads
from whatsit.chat.schema import (
    MAX_ANSWER,
    MAX_CALLS,
    MAX_CITES,
    MAX_READS,
    MAX_TEXT,
    SEARCH_MAX,
    SEARCH_MIN,
    Answer,
    Change,
    Ledger,
    ProposalOut,
    Step,
)
from whatsit.find.shortlist import place_path, place_paths
from whatsit.recognise.rules import LIMITS, NEW_TAG_LENGTH, clean_text
from whatsit.schemas import Cited, Part, Place, User

MARK = re.compile(r"\[(i\d+)\]")
# the person's own words that ask for a change: only these let a proposal through
CHANGE = re.compile(
    r"\b(tidy|tidying|rename|clean ?up|clean|fix|organi[sz]e|reorgani[sz]e|reword|rewrite|"
    r"retag|tag|untag|label|mark|set|put|call|relocate|categori[sz]e|recategori[sz]e|group|"
    r"merge|add|remove|improve|correct|update|change|edit|move|sort out)\b",
    re.IGNORECASE,
)
# "yes", "do that", "go ahead": the person agrees to what they asked for before
AFFIRM = re.compile(
    r"^\W*(yes|yep|yeah|ok|okay|sure|please do|do (that|it|so)|go ahead|go for it|"
    r"sounds good|that works)\b",
    re.IGNORECASE,
)
TEXT_FIELDS = ("name", "description", "notes", "manufacturer", "model_number")
NEW_TAGS = 2


def _asks_for_change(question: str, history: list[tuple[str, str]]) -> bool:
    if CHANGE.search(question):
        return True
    if not AFFIRM.search(question):
        return False
    before = next((t for role, t in reversed(history) if role == "person"), "")
    return bool(CHANGE.search(before))


def _change(c: Change, ledger: Ledger) -> Change | None:
    """None unless the item was read in this message. Text is cleaned; a place that is not one
    of the person's places and a tag code that was not offered are dropped."""
    if c.ref not in ledger.items:
        return None
    said = c.model_dump()
    text = {f: (clean_text(said[f], LIMITS[f]) or None) if said[f] is not None else None
            for f in TEXT_FIELDS}  # fmt: skip
    new = [n for n in (clean_text(t, NEW_TAG_LENGTH) for t in c.new_tags) if n][:NEW_TAGS]
    return Change(
        ref=c.ref, **text,
        tags=list(dict.fromkeys(t for t in c.tags if t in ledger.tags)),
        new_tags=list(dict.fromkeys(new)),
        place=c.place if c.place in ledger.places else None,
    )  # fmt: skip


def spoken(text: str, pieces: list[Part] | None, cited: list[Cited]) -> str:
    """An earlier answer as it was heard: the cited name where an item chip was, never a ref,
    which means nothing in a later message. Without parts, the text with its markers cut."""
    if pieces is None:
        return unmarked(text)
    names = {c.id: c.name for c in cited}
    return unmarked("".join(p.text or names.get(p.item or "", "") for p in pieces))


def nothing(collection: str) -> str:
    return f"I couldn't find that in {clean_text(collection, 100) or 'this collection'}."


def _clean(
    answer: Answer, ledger: Ledger, question: str, history: list[tuple[str, str]], collection: str
) -> Answer:
    cites = list(dict.fromkeys(c for c in answer.cites if c in ledger.items))[:MAX_CITES]
    proposal = None
    if answer.proposal is not None and _asks_for_change(question, history):
        seen: set[str] = set()
        changes = []
        for c in answer.proposal.items:
            if c.ref not in seen and (kept := _change(c, ledger)) is not None:
                seen.add(c.ref)
                changes.append(kept)
        if changes:
            proposal = ProposalOut(items=changes, reason=clean_text(answer.proposal.reason, 200))
    text = clean_text(answer.text, MAX_ANSWER) or nothing(collection)
    return Answer(text=text, cites=cites, proposal=proposal)


async def _opening(state: Any, reads: Reads, question: str):
    """What the first call needs: the provider, the question, the ledger, places, tags and the
    free first search."""
    provider = state.ai.provider()  # raises Paused when AI is off, before anything is read
    question = clean_text(question, MAX_TEXT)
    ledger = Ledger()
    places, tags = reads.place_list(ledger), reads.tag_list(ledger)
    seen: list[dict] = []
    if len(question) >= SEARCH_MIN:
        rows = await reads.seed(ledger, question)
        seen.append(
            {"read": "search", "for": question[:SEARCH_MAX], "items": reads.offer(ledger, rows)}
        )
    return provider, question, ledger, places, tags, seen


async def first_step(
    state: Any, user: User, reads: Reads, question: str, collection: str, task_text: str
) -> Step:
    """Only the first call of `ask`, with `task_text` as the editable words. Reads only."""
    provider, question, ledger, places, tags, seen = await _opening(state, reads, question)
    prompt = chat_prompt(question, [], ledger, places, tags, False, seen, collection, task_text)
    got = await state.ai.generate(
        "chat", [], prompt, Step, person_id=user.id, group_id=None, provider=provider
    )
    return got.value


async def ask(
    state: Any,
    user: User,
    reads: Reads,
    question: str,
    history: list[tuple[str, str]],
    collection: str = "",
) -> tuple[Answer, Ledger]:
    """Raises `Paused` (before any read or call), `AiError`; Homebox errors pass through."""
    ai = state.ai
    provider, question, ledger, places, tags, seen = await _opening(state, reads, question)
    for call in range(MAX_CALLS):
        last = call == MAX_CALLS - 1 or ledger.used >= MAX_READS
        prompt = chat_prompt(
            question,
            history,
            ledger,
            places,
            tags,
            last,
            seen,
            collection,
            ai.instructions("chat"),
        )
        got = await ai.generate(
            "chat", [], prompt, Answer if last else Step,
            person_id=user.id, group_id=None, provider=provider,
        )  # fmt: skip
        value = got.value
        step = None if last else value
        answer = value if last else value.answer
        if answer is not None:
            return _clean(answer, ledger, question, history, collection), ledger
        for read in step.reads if step else []:
            seen.append({"read": read.tool, "of": read.arg, **await reads.run(ledger, read)})
    return Answer(
        text=nothing(collection), cites=[], proposal=None
    ), ledger  # unreachable: last gives one


def parts(
    text: str,
    cites: list[str],
    ledger: Ledger,
    *,
    tree: list[Place],
    homebox_url: str | None,
) -> tuple[list[Part], list[Cited]]:
    """The answer as text and item pieces, and one card per item read and cited or marked. Names,
    place paths and links come from the rows read, never from the AI; a marker or ref that was
    not read is dropped."""
    cards: dict[str, Cited] = {}
    paths = place_paths(tree)

    def card(ref: str) -> Cited | None:
        row = ledger.items.get(ref)
        if row is None or not isinstance(row.get("id"), str):
            return None
        if ref not in cards:
            if len(cards) >= MAX_CITES:
                return None
            item_id = row["id"]
            cards[ref] = Cited(
                id=item_id,
                name=clean_text(str(row.get("name") or ""), 255),
                place=place_path(paths, row),
                url=f"{homebox_url.rstrip('/')}/item/{item_id}" if homebox_url else None,
            )
        return cards[ref]

    out: list[Part] = []

    def say(piece: str) -> None:
        if not piece:
            return
        if out and out[-1].text is not None:
            out[-1] = Part(text=out[-1].text + piece)
        else:
            out.append(Part(text=piece))

    pos = 0
    for m in MARK.finditer(text):
        say(text[pos : m.start()])
        pos = m.end()
        if (c := card(m.group(1))) is not None:
            out.append(Part(item=c.id))
    say(text[pos:])
    for ref in cites:
        card(ref)
    return out, list(cards.values())
