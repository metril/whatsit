"""Find: look at one photo, search Homebox with what was seen, rank what turned up. Reads only:
nothing here writes to Homebox, to the database or to disk, and it imports nothing from saving.

The AI's words are checked against the schema, and a ref that is not on the shortlist is dropped.
Places come from Homebox, never from the AI."""

from typing import Any

from whatsit.find.photo import ai_image
from whatsit.find.prompt import look_prompt, rank_prompt
from whatsit.find.schema import Look, Rank
from whatsit.find.shortlist import find_tokens, suspects
from whatsit.homebox_client import HomeboxClient
from whatsit.recognise.rules import clean_text
from whatsit.schemas import Found, FoundItem
from whatsit.users import User

MAX_RESULTS = 5
REASON_CHARS = 160


async def find(state: Any, user: User, client: HomeboxClient, data: bytes) -> Found:
    """Raises `Paused` (before any call), `NotAPhoto` and `AiError`; Homebox errors pass through."""
    ai = state.ai
    provider = ai.provider()  # raises Paused when AI is off, before the photo is touched
    image = await state.photos.thread(ai_image, data, provider)
    looked = await ai.generate(
        "find",
        [image],
        look_prompt(ai.instructions("find_look")),
        Look,
        person_id=user.id,
        group_id=None,
        provider=provider,
    )
    look = looked.value
    named = look.name or f"{look.maker} {look.model}".strip()
    seen = clean_text(named or (look.text or look.words or [""])[0], 80)
    tokens = find_tokens(look.name, look.maker, look.model, look.text, look.words)
    if look.nothing or not tokens:
        return Found(state="nothing", looked_for="", results=[])
    shortlist = await suspects(client, tokens)
    if not shortlist:
        return Found(state="not_found", looked_for=seen, results=[])
    ranked = await ai.generate(
        "find", [], rank_prompt(look, shortlist, ai.instructions("find_rank")), Rank,
        person_id=user.id, group_id=None, provider=provider,
    )  # fmt: skip
    by_ref = {s.ref: s for s in shortlist}
    homebox_url = state.settings.get().homebox_url
    results: list[FoundItem] = []
    for pick in ranked.value.picks:
        s = by_ref.pop(pick.item, None)  # unknown or repeated: nothing to take
        if s is None:
            continue
        results.append(
            FoundItem(
                id=s.item_id,
                name=s.name,
                place=s.place,
                reason=clean_text(pick.reason, REASON_CHARS),
                likely=pick.likely,
                url=f"{homebox_url.rstrip('/')}/item/{s.item_id}" if homebox_url else None,
            )
        )
    results = results[:MAX_RESULTS]
    return Found(state="found" if results else "not_found", looked_for=seen, results=results)
