"""Sizes are never guessed: a size survives only if its numbers are in the text the AI read."""

from whatsit.recognise.rules import clean_found
from whatsit.recognise.schema import Found


def found(**over) -> Found:
    base = dict(
        name="Wood screws",
        description="Brass.",
        manufacturer="",
        model_number="",
        serial_number="",
        size="",
        size_source="none",
        size_text="",
        needs_size=False,
        quantity=1,
        assortment=False,
        tags=[],
        notes="",
        sure=True,
        photo=1,
        box=[],
    )
    return Found(**{**base, **over})


def check(**over):
    return clean_found(found(**over))


def test_size_without_source_is_cleared():
    item = check(size="M3x12", size_source="none", size_text="M3x12")
    assert item.size == ""
    assert "size_needed" in item.checks


def test_size_not_in_read_text_is_cleared():
    assert check(name="Pipe", size="M3x12", size_source="label", size_text="M3x1 2").size == ""
    assert check(name="Pipe", size="12", size_source="label", size_text="120").size == ""
    assert check(name="Pipe", size="M3x12", size_source="label", size_text="M3x12").size == "M3x12"
    assert check(name="Pipe", size="12,5 mm", size_source="label", size_text="12.5mm").size


def test_word_sizes_need_the_whole_word():
    assert check(name="Cells", size="AA", size_source="label", size_text="Type AA").size == "AA"
    assert check(name="Cells", size="AA", size_source="label", size_text="AAA").size == ""
    assert check(name="Shirt", size="XL", size_source="label", size_text="size xl").size == "XL"


def test_size_in_name_is_stripped():
    item = check(name="Screws 12 mm", description='3/8" bolt, 8 x 40', notes="about 5 cm")
    assert item.name == "Screws"
    assert "3/8" not in item.description and "8 x 40" not in item.description
    assert "cm" not in item.notes


def test_kept_size_may_stay_in_text():
    item = check(
        name="Washers 12 mm", size="12 mm", size_source="packaging", size_text="12 mm washers"
    )
    assert item.name == "Washers 12 mm"
    assert item.checks == []


def test_unit_missing_from_read_text_needs_confirming():
    item = check(name="Rod", size="12 mm", size_source="label", size_text="12")
    assert item.size == "12 mm" and "size_unconfirmed" in item.checks


def test_fastener_always_needs_size():
    for name in ("Hex key set", "Drill bits", "Threaded rod", "Wall anchors", "Nuts", "Rivets"):
        assert "size_needed" in check(name=name).checks, name
    for name in ("Nut butter", "Walnut bowl", "Screwdriver"):
        assert "size_needed" not in check(name=name).checks, name
    assert "size_needed" in check(name="Cable", needs_size=True).checks


def test_model_names_are_not_sizes():
    item = check(name="M2 MacBook", description="1 TB, 18 V battery", size="x")
    assert item.name == "M2 MacBook"
    assert item.description == "1 TB, 18 V battery"
    assert check(name="Milwaukee M12 drill").name == "Milwaukee M12 drill"
    assert check(name="3M tape").name == "3M tape"
    screw = check(name="M3 screws #8")
    assert screw.name == "screws"


def test_assortment_is_one_item_and_never_sure():
    item = check(name="Screw assortment", assortment=True, needs_size=True, sure=True)
    assert "assortment" in item.checks and "size_needed" not in item.checks
    assert item.quantity == 1


def test_ruler_size_needs_confirming():
    item = check(name="Rod", size="30 mm", size_source="RULER", size_text="30 mm")
    assert item.size == "30 mm" and "size_unconfirmed" in item.checks
    item = check(name="Rod", size="30 mm", size_source="Caliper", size_text="30 mm")
    assert "size_unconfirmed" in item.checks


def test_unsure_is_a_check():
    assert check(name="Lamp", sure=False).checks == ["ai_unsure"]
