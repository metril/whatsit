"""Ask: at most three AI calls, at most 12 Homebox reads, and an answer whose cards are built here.

Reads only. Nothing in this package changes Homebox. The AI's words are checked against the schema;
a ref that was not read in this message is dropped; place paths and links come from Homebox and
from code, never from the AI. A proposal is data: it is kept only when the person's own question
asks for a change, and only for items read in this message."""

import re
from typing import Any

from whatsit.chat.prompt import chat_prompt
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
    Ledger,
    ProposalOut,
    Step,
)
from whatsit.find.shortlist import place_path
from whatsit.recognise.rules import clean_text
from whatsit.schemas import Cited, Part, Place, User

MARK = re.compile(r"\[(i\d+)\]")
# the person's own words that ask for a change: only these let a proposal through
CHANGE = re.compile(
    r"\b(tidy|tidying|rename|clean ?up|fix|organi[sz]e|reorgani[sz]e|reword|rewrite|retag|"
    r"improve|correct|update|change|edit|move|sort out)\b",
    re.IGNORECASE,
)
NOTHING = "I could not find an answer to that."


def _clean(answer: Answer, ledger: Ledger, question: str) -> Answer:
    cites = list(dict.fromkeys(c for c in answer.cites if c in ledger.items))[:MAX_CITES]
    proposal = None
    if answer.proposal is not None and CHANGE.search(question):
        refs = list(dict.fromkeys(r for r in answer.proposal.items if r in ledger.items))
        if refs:
            proposal = ProposalOut(items=refs, note=clean_text(answer.proposal.note, 200))
    text = clean_text(answer.text, MAX_ANSWER) or NOTHING
    return Answer(text=text, cites=cites, proposal=proposal)


async def ask(
    state: Any, user: User, reads: Reads, question: str, history: list[tuple[str, str]]
) -> tuple[Answer, Ledger]:
    """Raises `Paused` (before any read or call), `AiError`; Homebox errors pass through."""
    ai = state.ai
    provider = ai.provider()  # raises Paused when AI is off, before anything is read
    question = clean_text(question, MAX_TEXT)
    ledger = Ledger()
    places, tags = reads.place_list(ledger), reads.tag_list(ledger)
    seen: list[dict] = []
    if len(question) >= SEARCH_MIN:
        rows = await reads.seed(ledger, question)
        seen.append(
            {"read": "search", "for": question[:SEARCH_MAX], "items": reads.offer(ledger, rows)}
        )
    for call in range(MAX_CALLS):
        last = call == MAX_CALLS - 1 or ledger.used >= MAX_READS
        prompt = chat_prompt(question, history, ledger, places, tags, last, seen)
        got = await ai.generate(
            "chat", [], prompt, Answer if last else Step,
            person_id=user.id, group_id=None, provider=provider,
        )  # fmt: skip
        value = got.value
        step = None if last else value
        answer = value if last else value.answer
        if answer is not None:
            return _clean(answer, ledger, question), ledger
        for read in step.reads if step else []:
            seen.append({"read": read.tool, "of": read.arg, **await reads.run(ledger, read)})
    return Answer(text=NOTHING, cites=[], proposal=None), ledger  # unreachable: last gives one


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

    def card(ref: str) -> Cited | None:
        row = ledger.items.get(ref)
        if row is None or not isinstance(row.get("id"), str):
            return None
        if ref not in cards:
            item_id = row["id"]
            cards[ref] = Cited(
                id=item_id,
                name=clean_text(str(row.get("name") or ""), 255),
                place=place_path(tree, row),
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
