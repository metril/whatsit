import asyncio
import json
import shutil

import pytest
from fake_ai import CLAUDE, HOSTILE, SECRET, SPECS, FakeAi, Resp, down
from pictures import jpeg

from whatsit import cli, photo_check, services
from whatsit.db import Database
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore

HAIKU = "anthropic=claude-haiku-5-5"
OPENAI = "openai=gpt-6-luna"


def found(**over) -> dict:
    base = dict(
        name="Hammer", description="", manufacturer="", model_number="", serial_number="",
        size="", size_source="none", size_text="", needs_size=False, quantity=1,
        assortment=False, tags=[], new_tags=[], notes="", sure=True, photo=1, box=[10, 10, 100, 80],
    )  # fmt: skip
    return {**base, **over}


def reply(*items: dict, service="anthropic") -> Resp:
    return SPECS[service].ok(json.dumps({"items": list(items)}), 1000, 200)


@pytest.fixture
def fake(monkeypatch):
    f = FakeAi()
    for model in ("claude-haiku-5-5", "claude-sonnet-5-5"):
        method, _, ok = SPECS["anthropic"].pre[0]
        f.on(method, f"https://api.anthropic.com/v1/models/{model}", ok)
    monkeypatch.setattr(services, "exchange", f.exchange)
    return f


async def seed(data_dir, **values):
    values = {
        "anthropic_key": SECRET,
        "ai_provider": "anthropic",
        "ai_model": "claude-haiku-5-5",
    } | values
    db = await Database.open(data_dir / "whatsit.db")
    store = await SettingsStore.load(db, SecretBox.open(data_dir, has_secrets=False))
    await store.update(values)
    await db.close()


def shots(root, *names):
    """Plain files are one photo each; a name ending in "/" is a folder with two photos."""
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        if name.endswith("/"):
            (root / name).mkdir()
            (root / name / "1.jpg").write_bytes(jpeg((300, 200)))
            (root / name / "2.jpg").write_bytes(jpeg((300, 200)))
        else:
            (root / name).write_bytes(jpeg((300, 200)))
    return root


def answers(photos, *rows):
    lines = ["photo,name,maker,model,size,quantity", *rows]
    (photos / "answers.csv").write_text("\n".join(lines) + "\n")


@pytest.fixture
async def rig(tmp_path, data_dir):
    await seed(data_dir)
    photos = shots(tmp_path / "check" / "photos", "a.jpg", "b/", "c.jpg")
    answers(
        photos,
        "a.jpg,Hammer,,,,1",
        "b,M3 screws,,,M3x8,10",
        "b,drill|driver,Acme,X1,,1",
        "c.jpg,Tape,,,,1",
    )
    return photos, tmp_path / "check" / "out", data_dir


async def check(rig, *models, yes=True, ask=None):
    photos, out, data = rig
    return await photo_check.run(
        photos=photos, out=out, data_dir=data, models=list(models or [HAIKU]), yes=yes,
        ask=ask or (lambda _: "y"),
    )  # fmt: skip


def results(rig) -> dict:
    return json.loads((rig[1] / "results.json").read_text())


def model(res: dict, name="claude-haiku-5-5") -> dict:
    return next(m for m in res["models"] if m["model"] == name)


async def test_scores_against_answers(rig, fake):
    fake.on(
        "POST", CLAUDE,
        # a: a size the AI had no way to read; our rules drop it
        reply(found(name="Hammer", size="12 in")),
        # b: the screws are right, the drill is missed
        reply(found(name="M3 screws", size="M3x8", size_source="packaging", size_text="M3x8",
                    quantity=10, needs_size=True)),
        # c: the tape, and something that is not there
        reply(found(name="Tape"), found(name="Glue")),
    )  # fmt: skip
    assert await check(rig) == 0
    m = model(results(rig))
    assert (m["items"]["expected"], m["items"]["found"]) == (4, 3)
    assert (m["items"]["missed"], m["items"]["extra"]) == (1, 1)
    assert m["names_right"] == 3 and m["quantity_right"] == 3
    assert m["size"]["after_rules"] == {"read": 1, "missed": 0, "wrong": 0}
    assert m["size"]["before_rules"] == {"read": 1, "missed": 0, "wrong": 1}
    assert m["passed"] is False  # 3 of 4 found is under 90%
    assert m["errors"] == {}
    assert (rig[1] / "report.html").is_file()


async def test_a_clean_run_passes(rig, fake):
    fake.on(
        "POST", CLAUDE,
        reply(found(name="Hammer")),
        reply(found(name="M3 screws", size="M3x8", size_source="packaging", size_text="M3x8",
                    quantity=10), found(name="Cordless driver", manufacturer="Acme",
                    model_number="X1")),
        reply(found(name="Tape")),
    )  # fmt: skip
    assert await check(rig) == 0
    m = model(results(rig))
    assert m["passed"] is True
    assert m["makers"]["right"] == 1 and m["models_no"]["right"] == 1


async def test_refuses_to_write_in_a_git_folder_or_data(rig, tmp_path):
    photos, out, data = rig
    (tmp_path / "check" / ".git").mkdir()
    with pytest.raises(SystemExit, match="Git"):
        await check(rig)
    (tmp_path / "check" / ".git").rmdir()
    with pytest.raises(SystemExit, match="data"):
        await check((photos, data / "results", data))
    with pytest.raises(SystemExit, match="data"):
        await check((data, out, data))
    out.mkdir()
    (out / "old.txt").write_text("keep")
    with pytest.raises(SystemExit, match="empty"):
        await check(rig)
    assert (out / "old.txt").read_text() == "keep"


async def test_asks_before_spending(rig, fake, capsys):
    asked = []
    code = await check(rig, HAIKU, yes=False, ask=lambda q: asked.append(q) or "n")
    assert code != 0 and not fake.calls and len(asked) == 1
    said = capsys.readouterr().out
    assert "4 photos" in said and "claude-haiku-5-5" in said and "$" in said
    assert not (rig[1] / "results.json").exists()


async def test_check_counts_towards_the_limit(rig, fake, data_dir):
    fake.on("POST", CLAUDE, reply(found()))
    assert await check(rig) == 0
    db = await Database.open(data_dir / "whatsit.db", migrate=False)
    rows = await db.fetchall("SELECT task, state, cost_micro, person_id FROM ai_usage")
    await db.close()
    assert len(rows) == 3 and {r["task"] for r in rows} == {"Photo check"}
    assert all(r["state"] == "settled" and r["cost_micro"] > 0 for r in rows)
    cost = model(results(rig))["cost"]
    assert cost["real_usd"] > 0
    assert model(results(rig))["photos"] == 4 and model(results(rig))["groups"] == 3
    assert cost["per_photo_usd"] == pytest.approx(cost["real_usd"] / 4)  # photos, not groups
    # a limit already used up stops the calls, and the check says why
    await seed(data_dir, monthly_limit_usd=0.0001)
    fake.calls.clear()
    shutil.rmtree(rig[1])
    assert await check(rig) == 0
    assert not fake.calls
    assert model(results(rig))["errors"] == {"limit": 3}


async def test_one_service_failing_does_not_stop_the_others(rig, fake, data_dir):
    await seed(data_dir, openai_key="sk-openai-other")
    fake.on("POST", CLAUDE, down())
    fake.on("POST", SPECS["openai"].url, reply(found(name="Hammer"), service="openai"))
    assert await check(rig, HAIKU, OPENAI) == 0
    res = results(rig)
    assert model(res)["errors"] == {"connection": 3}
    assert model(res, "gpt-6-luna")["items"]["found"] >= 1
    assert "sk-openai-other" not in (rig[1] / "results.json").read_text()


async def test_report_has_no_key_and_escapes_names(rig, fake, capsys):
    photos = rig[0]
    answers(photos, f'a.jpg,"{HOSTILE}",,,,1', "b,x,,,,1", "c.jpg,y,,,,1")
    fake.on("POST", CLAUDE, reply(found(name=HOSTILE)))
    assert await check(rig) == 0
    html = (rig[1] / "report.html").read_text()
    assert "<img src=x" not in html and "&lt;img src=x" in html
    for text in (html, (rig[1] / "results.json").read_text(), capsys.readouterr().out):
        assert SECRET not in text


async def test_writes_blank_answers_first(rig, fake):
    photos, out, _ = rig
    (photos / "answers.csv").unlink()
    assert await check(rig) != 0
    lines = (photos / "answers.csv").read_text().splitlines()
    assert lines[0] == "photo,name,maker,model,size,quantity"
    assert sorted(line.split(",")[0] for line in lines[1:]) == ["a.jpg", "b", "c.jpg"]
    assert not fake.calls and not (out / "results.json").exists()


async def test_different_database_version_is_refused(rig, fake, data_dir):
    db = await Database.open(data_dir / "whatsit.db")
    await db.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (99, 'x')")
    await db.close()
    with pytest.raises(SystemExit, match="version"):
        await check(rig)
    assert not fake.calls


async def test_open_without_migrating_changes_nothing(tmp_path):
    path = tmp_path / "x.db"
    with pytest.raises(RuntimeError, match="version"):
        await Database.open(path, migrate=False)  # a new file is not the right version either
    db = await Database.open(tmp_path / "y.db")
    await db.close()
    db = await Database.open(tmp_path / "y.db", migrate=False)
    await db.close()


async def test_cli_runs_the_check(rig, fake, capsys):
    photos, out, data = rig
    fake.on("POST", CLAUDE, reply(found()))
    argv = ["photo-check", "--photos", str(photos), "--out", str(out), "--data-dir", str(data),
            "--model", HAIKU, "--yes"]  # fmt: skip
    assert await asyncio.to_thread(cli.main, argv) == 0
    assert (out / "report.html").is_file()
    assert cli.parse_args(argv).model == [HAIKU]


async def test_blank_answers_are_refused_before_asking(rig, fake):
    photos = rig[0]
    answers(photos, "a.jpg,,,,,", "b,,,,,")
    asked = []
    with pytest.raises(SystemExit, match="Fill in"):
        await check(rig, yes=False, ask=lambda q: asked.append(q) or "y")
    assert not asked and not fake.calls


async def test_answers_not_saved_as_utf8_are_explained(rig, fake):
    (rig[0] / "answers.csv").write_bytes(
        "photo,name,maker,model,size,quantity\na.jpg,caf\xe9\n".encode("cp1252")
    )
    with pytest.raises(SystemExit, match="UTF-8"):
        await check(rig)
    assert not fake.calls


def test_cost_estimate_counts_the_saved_prompt():
    from jobs_kit import Fake
    from pictures import jpeg as pic

    from whatsit.ai.prices import key
    from whatsit.photo_check import Loaded, most_it_can_cost

    loaded = {"a": Loaded(views=[("p", pic())], thumbs=[], ok=True)}
    prices = {key("anthropic", "claude-opus-5-5"): [5.0, 25.0]}
    short = most_it_can_cost(Fake(), loaded, prices)
    long = most_it_can_cost(Fake(), loaded, prices, "word " * 800)
    assert short is not None and long is not None and long > short
