"""Field rules and Homebox custom fields: admin words stay in the editable part, custom fields
are filled by the AI only while reading, and reach Homebox only after approval, never over a
value."""

import json
from pathlib import Path

import pytest
import respx
from conftest import login_as
from fake_homebox import new_id
from save_kit import open_world
from test_drafts_review import patch, seed
from test_recognise import found as found_item
from test_recognise import go, rig  # noqa: F401
from test_saving import save

from whatsit.compose import FENCE, compose
from whatsit.homebox_client import put_body
from whatsit.recognise.prompt import NEW_TAGS, RULES, TASK
from whatsit.tidy.prompt import tidy_prompt

REAL = json.loads((Path(__file__).parent / "homebox_item_0271.json").read_text())
RULES_ON = {
    "fields": {"name": "Start with the brand.", "serial_number": "Serial stays blank."},
    "custom": [{"name": "Voltage", "rule": "Volts printed on it. Use {braces} as they are."}],
}


@pytest.fixture
async def world(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        w = await open_world(mock, tmp_path)
        yield w
        await w.close()


# -- what is sent --------------------------------------------------------------------------------


async def test_rules_sent_in_editable_zone_before_fence(rig):  # noqa: F811
    ai, script = rig([found_item()])
    ai._settings.values = type(ai._settings.values)(monthly_limit_usd=5, field_rules=RULES_ON)
    await go(ai, tags=[])
    system = script.asked[0][0].system
    fence = system.index(FENCE)
    for text in ("Start with the brand.", "Serial stays blank.", "Voltage", "{braces}", "c1"):
        assert 0 <= system.index(text) < fence, text
    assert system.index(RULES.splitlines()[0]) > fence
    assert system.count(FENCE) == 1


async def test_empty_rules_send_nothing(rig):  # noqa: F811
    ai, script = rig([found_item()])
    await go(ai, tags=[])
    assert script.asked[0][0].system == compose(TASK, f"{RULES}\n{NEW_TAGS}")
    assert "Custom" not in script.asked[0][0].system


def test_tidy_gets_only_its_fields():
    from whatsit.schemas import FieldRules

    rules = FieldRules.model_validate(
        {
            "fields": {"name": "N rule", "notes": "Notes rule", "serial_number": "S rule",
                       "size": "Z rule", "quantity": "Q rule"},
            "custom": [{"name": "Voltage", "rule": "V rule"}],
        }
    )  # fmt: skip
    system = tidy_prompt({"name": "Drill"}, [], None, rules=rules).system
    assert "N rule" in system and "Notes rule" in system
    for left_out in ("S rule", "Z rule", "Q rule", "V rule", "Voltage"):
        assert left_out not in system
    assert system.index("N rule") < system.index(FENCE)


# -- what comes back -----------------------------------------------------------------------------


async def test_custom_codes_listed_and_unknown_code_dropped(rig):  # noqa: F811
    ai, script = rig(
        [found_item(custom=[{"code": "c1", "value": "18 V"}, {"code": "c9", "value": "x"}])]
    )
    ai._settings.values = type(ai._settings.values)(monthly_limit_usd=5, field_rules=RULES_ON)
    [item] = await go(ai, tags=[])
    assert item.custom == {"Voltage": "18 V"}
    assert "c9" not in script.asked[0][0].system


async def test_custom_value_cleaned_to_255(rig):  # noqa: F811
    ai, _ = rig([found_item(custom=[{"code": "c1", "value": "a\x00b\n" + "z" * 400}])])
    ai._settings.values = type(ai._settings.values)(monthly_limit_usd=5, field_rules=RULES_ON)
    [item] = await go(ai, tags=[])
    value = item.custom["Voltage"]
    assert (
        len(value) <= 255 and "\x00" not in value and "\n" not in value and value.startswith("ab ")
    )


async def test_custom_ignored_when_none_configured(rig):  # noqa: F811
    ai, _ = rig([found_item(custom=[{"code": "c1", "value": "18 V"}])])
    [item] = await go(ai, tags=[])
    assert item.custom == {}


async def test_size_rule_cannot_invent_size(rig):  # noqa: F811
    ai, script = rig(
        [found_item(name="Wood screws", size="M3x8", size_source="none", size_text="",
                    needs_size=True)]
    )  # fmt: skip
    ai._settings.values = type(ai._settings.values)(
        monthly_limit_usd=5, field_rules={"fields": {"size": "Always give a size."}, "custom": []}
    )
    [item] = await go(ai, tags=[])
    assert "Always give a size." in script.asked[0][0].system
    assert item.size == "" and "size_needed" in item.checks


# -- the settings --------------------------------------------------------------------------------


@pytest.fixture
async def admin(make_client):
    app, c = await make_client()
    await login_as(c, admin=True)
    return app, c


@pytest.mark.parametrize(
    "rules",
    [
        {"fields": {}, "custom": [{"name": f"F{n}", "rule": ""} for n in range(11)]},
        {
            "fields": {},
            "custom": [{"name": "Voltage", "rule": ""}, {"name": " voltage ", "rule": ""}],
        },
        {"fields": {"name": "x" * 301}, "custom": []},
        {"fields": {}, "custom": [{"name": "Voltage", "rule": "x" * 301}]},
        {"fields": {"colour": "x"}, "custom": []},
        {"fields": {}, "custom": [{"name": "", "rule": ""}]},
        {"fields": {"name": FENCE}, "custom": []},
    ],
)
async def test_field_rules_validation(admin, rules):
    _, c = admin
    r = await c.put("/api/v1/settings", json={"field_rules": rules})
    assert r.status_code == 422, r.text


async def test_field_rules_saved_and_shown(admin):
    app, c = admin
    r = await c.put("/api/v1/settings", json={"field_rules": RULES_ON})
    assert r.status_code == 200, r.text
    assert r.json()["field_rules"]["custom"][0]["name"] == "Voltage"
    assert (await c.get("/api/v1/settings")).json()["field_rules"]["fields"]["name"]
    r = await c.put("/api/v1/settings", json={"field_rules": None})
    assert r.json()["field_rules"] == {"fields": {}, "custom": []}


# -- drafts --------------------------------------------------------------------------------------


async def test_draft_patch_takes_only_configured_names(hb):
    await hb.app.state.settings.update({"field_rules": RULES_ON})
    _, _, _, did = await seed(hb)
    r = await patch(hb, did, custom={"Voltage": "18 V"})
    assert r.status_code == 200, r.text
    assert r.json()["custom"] == {"Voltage": "18 V"}
    r = await patch(hb, did, revision=2, custom={"Colour": "red"})  # not configured: left out
    assert r.status_code == 200 and r.json()["custom"] == {}  # the list sent is the whole list
    r = await patch(hb, did, revision=3, custom={"Voltage": "v" * 256})
    assert r.status_code == 422
    r = await patch(hb, did, revision=3, custom={"voltage": "12 V"})  # the configured spelling
    assert r.json()["custom"] == {"Voltage": "12 V"}


async def test_removed_custom_field_does_not_block_other_edits(hb):
    await hb.app.state.settings.update({"field_rules": RULES_ON})
    _, _, _, did = await seed(hb)
    assert (await patch(hb, did, custom={"Voltage": "18 V"})).status_code == 200
    await hb.app.state.settings.update({"field_rules": None})  # the admin removes it
    r = await patch(hb, did, revision=2, custom={"Voltage": "18 V"}, notes="still saves")
    assert r.status_code == 200, r.text
    assert r.json()["notes"] == "still saves" and r.json()["custom"] == {}


async def test_removed_custom_field_reported_and_logged(hb, caplog):
    await hb.app.state.settings.update({"field_rules": RULES_ON})
    _, _, _, did = await seed(hb)
    assert (await patch(hb, did, custom={"Voltage": "18 V"})).status_code == 200
    await hb.app.state.settings.update({"field_rules": None})
    with caplog.at_level("INFO"):
        r = await patch(hb, did, revision=2, custom={"Voltage": "secret-value"})
    assert r.json()["dropped_custom"] == ["Voltage"]
    ours = [m for m in caplog.messages if "removed custom field" in m]
    assert ours == ["dropped 1 removed custom field(s)"]
    assert "Voltage" not in caplog.text and "secret-value" not in caplog.text


async def test_custom_field_names_for_everyone(hb, make_client):
    await hb.app.state.settings.update({"field_rules": RULES_ON})
    r = await hb.client.get("/api/v1/custom-fields")  # hb is not an admin
    assert r.status_code == 200
    assert r.json() == [{"name": "Voltage", "type": "text"}]
    assert "rule" not in r.text.lower() and "braces" not in r.text
    anonymous = hb.client.__class__(transport=hb.client._transport, base_url="https://test")
    assert (await anonymous.get("/api/v1/custom-fields")).status_code == 401
    await anonymous.aclose()


# -- saving --------------------------------------------------------------------------------------


def test_custom_field_shape_is_the_recorded_one():
    (old,) = REAL["fields"]
    assert set(old) == {"id", "type", "name", "textValue", "numberValue", "booleanValue"}
    new = {"name": "Colour", "type": "text", "textValue": "red"}
    body = put_body(REAL, {"fields": [*REAL["fields"], new]})
    assert body["fields"] == [old, new] and "id" not in new


async def test_custom_saved_only_after_approval(world):
    w = world
    (did,) = await w.seed(custom={"Voltage": "18 V"})
    await w.db.execute(
        "UPDATE drafts SET state = 'ready', approved_by = NULL, approved_at = NULL WHERE id = ?",
        (did,),
    )
    await save(w)
    assert w.items() == [] and w.fake.posts == [] and w.fake.puts == []
    await w.db.execute(
        "UPDATE drafts SET state = 'approved', approved_by = ?, approved_at = '2026-12-13' "
        "WHERE id = ?",
        (w.people["Alex"], did),
    )
    await save(w)
    (put,) = w.fake.puts
    assert put["fields"] == [{"name": "Voltage", "type": "text", "textValue": "18 V"}]


async def test_custom_field_never_overwrites(world, monkeypatch):
    from test_saving import dies, kill_at

    w = world
    (did,) = await w.seed(custom={"Voltage": "18 V", "Colour": "red"})
    kill_at(monkeypatch, w, "update_item", "before")
    await dies(w)
    (item,) = w.items()
    mine = {"id": new_id(), "type": "text", "name": "voltage", "textValue": "12 V",
            "numberValue": 0, "booleanValue": False}  # fmt: skip
    other = {"id": new_id(), "type": "number", "name": "Weight", "textValue": "",
             "numberValue": 3, "booleanValue": False}  # fmt: skip
    item["fields"] = [mine, other]
    monkeypatch.undo()
    w.clock.advance(31)
    await w.saver().drain()
    (put,) = w.fake.puts
    assert put["fields"] == [mine, other, {"name": "Colour", "type": "text", "textValue": "red"}]
    assert (await w.draft(did))["state"] == "saved"


async def test_existing_item_add_ignores_custom(world):
    from test_saving_existing import aim, stock

    w = world
    (did,) = await w.seed(custom={"Voltage": "18 V"})
    item = stock(w, fields=[])
    await aim(w, did, item["id"], add=True)
    await save(w)
    assert w.fake.puts == [] or all("fields" not in p or p["fields"] == [] for p in w.fake.puts)
    assert item["fields"] == []
