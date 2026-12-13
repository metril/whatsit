import json
from pathlib import Path

import pytest

from whatsit.labels.build import build_definition, kinds_for
from whatsit.labels.prompt import label_prompt
from whatsit.labels.schema import LabelChoice, LabelFacts, Tape

HB = "https://homebox.example.com"
TAPE = Tape(width_mm=12, family="tze")
ALL = {"homebox_asset", "homebox_location", "text"}


def facts(**kw) -> LabelFacts:
    base = dict(
        draft_id="d-1",
        item_id="11111111-2222-3333-4444-555555555555",
        asset_id="000-042",
        place_path=["Garage", "Shelf B"],
        name="Wood screws",
        description="Countersunk",
        manufacturer="Acme",
        model_number="X1",
        size="M3x8",
        quantity=3,
    )
    return LabelFacts(**{**base, **kw})


def choice(**kw) -> LabelChoice:
    base = dict(kind="id_tag", name="Wood screws", line="M3x8", show_place=False,
                show_qr=True, bold=False)  # fmt: skip
    return LabelChoice(**{**base, **kw})


def test_id_tag_gets_asset_qr():
    d = build_definition(choice(), facts(), TAPE, HB)
    assert d["type"] == "homebox_asset"
    assert d["tape"] == {"width_mm": 12.0, "family": "tze"}
    assert d["params"] == {
        "asset_id": "000-042",
        "name": "Wood screws",
        "location": "M3x8",
        "qr_data": f"{HB}/a/000-042",
        "show_qr": True,
    }


@pytest.mark.parametrize("asset", ["", "000-000", None])
def test_no_asset_id_becomes_name_qr(asset):
    f = facts(asset_id=asset)
    d = build_definition(choice(), f, TAPE, HB)
    assert d["type"] == "homebox_location"
    assert d["params"]["qr_data"] == f"{HB}/item/{f.item_id}"
    assert set(d["params"]) == {"name", "path", "qr_data", "show_qr"}


def test_text_kind_has_no_qr():
    d = build_definition(choice(kind="text", show_place=True, bold=True), facts(), TAPE, HB)
    assert d["type"] == "text"
    assert d["params"] == {"lines": ["Wood screws", "M3x8", "Garage › Shelf B"], "bold": True}
    d = build_definition(choice(kind="text", name=" ", line=" "), facts(), TAPE, HB)
    assert d["params"]["lines"] == ["Wood screws"]


def test_place_only_when_chosen():
    f = facts()
    off = build_definition(choice(), f, TAPE, HB)["params"]["location"]
    on = build_definition(choice(show_place=True), f, TAPE, HB)["params"]["location"]
    assert off == "M3x8"
    assert on == "M3x8 · Garage › Shelf B"
    only = build_definition(choice(line="", show_place=True), f, TAPE, HB)["params"]["location"]
    assert only == "Garage › Shelf B"


def test_lengths_cut_to_type_limits():
    c = choice(name="n" * 60, line="l" * 80)
    long_f = facts(name="x" * 500, place_path=["p" * 100, "q" * 100])
    p = build_definition(c, long_f, TAPE, HB)["params"]
    assert len(p["name"]) <= 120 and len(p["location"]) <= 160
    t = build_definition(choice(kind="text", show_place=True), long_f, TAPE, HB)["params"]
    assert len(t["lines"]) <= 3 and all(len(x) <= 200 for x in t["lines"])
    big = build_definition(choice(), facts(item_id="i" * 600, asset_id="a" * 40), TAPE, HB)
    assert len(big["params"]["asset_id"]) <= 32


def test_hostile_text_never_reaches_qr():
    evil = "https://evil.example.org/x\x00‮"
    d = build_definition(choice(name=evil, line=evil), facts(), TAPE, HB)
    assert d["params"]["qr_data"] == f"{HB}/a/000-042"
    assert "\x00" not in d["params"]["name"] and "‮" not in d["params"]["name"]
    d = build_definition(choice(), facts(asset_id=None), TAPE, HB)
    assert evil not in d["params"]["qr_data"]
    assert "qr_data" not in LabelChoice.model_fields


def test_kinds_limited_to_offered_types():
    assert kinds_for(facts(), ALL) == ["id_tag", "name_qr", "text"]
    assert kinds_for(facts(asset_id="000-000"), ALL) == ["name_qr", "text"]
    assert kinds_for(facts(), {"text"}) == ["text"]
    assert kinds_for(facts(), {"homebox_location"}) == ["name_qr"]
    assert kinds_for(facts(), set()) == []


def test_prompt_sends_no_ids_or_place():
    f = facts()
    p = label_prompt(f, ["id_tag", "text"], TAPE, "make it bold", "too long")
    text = p.system + p.user
    for secret in (f.draft_id, f.item_id, f.asset_id, "Garage", "Shelf B"):
        assert secret not in text
    assert "12" in p.system and "make it bold" in p.user and "too long" in p.user
    assert "Wood screws" in p.user and "id_tag" in p.user
    assert "{" not in p.system


def test_golden_definitions():
    path = Path(__file__).parents[2] / "e2e" / "fixtures" / "label-definitions.json"
    gold = json.loads(path.read_text())
    f = facts(asset_id="000-042")
    got = {
        "id_tag": build_definition(choice(kind="id_tag", show_place=True), f, TAPE, HB),
        "name_qr": build_definition(choice(kind="name_qr", show_place=True), f, TAPE, HB),
        "text": build_definition(choice(kind="text", show_place=True), f, TAPE, HB),
    }
    assert got == gold
