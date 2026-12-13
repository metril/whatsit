"""`whatsit photo-check`: read your own photos with each AI service and score the answers.

It uses the keys saved in whatsit and the same pictures, prompt, rules and `Ai.generate` as the
app, so it measures the real thing. Calls are counted in `ai_usage` as "Photo check" and stop at
the monthly limit. No tag names are sent and nothing reaches Homebox.
"""

import asyncio
import base64
import csv
import dataclasses
import html
import io
import json
import re
import statistics
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from whatsit.ai import AiError, Provider, prepare, provider_for
from whatsit.ai.client import MAX_OUTPUT, MAX_OUTPUT_AFTER_CUT, Ai, bound
from whatsit.ai.prices import lookup
from whatsit.db import Database
from whatsit.pictures import make_pictures
from whatsit.prompts import PromptStore
from whatsit.recognise import read_pairs
from whatsit.recognise.prompt import build, label
from whatsit.recognise.schema import Item, Recognised
from whatsit.secretbox import SecretBox
from whatsit.settings import SettingsStore
from whatsit.spending import Paused, Spending, micro

TASK = "Photo check"
COLUMNS = ["photo", "name", "maker", "model", "size", "quantity"]
SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
SERVICES = ("anthropic", "openai", "gemini", "ollama", "openai_compat")
PASS_FOUND, PASS_NAMES, PASS_MEDIAN_MS = 0.9, 0.8, 15_000
WRITABLE = "The folder must be writable for the user the program runs as."


@dataclass(frozen=True)
class Answer:
    names: list[str]  # alternatives, "drill|driver"
    maker: str
    model: str
    size: str  # empty: none can be read
    quantity: int


@dataclass(frozen=True)
class Group:
    name: str
    files: list[Path]


@dataclass
class Loaded:
    views: list[tuple[str, bytes]]  # (photo id, view JPEG); the id is the file's number
    thumbs: list[bytes]
    ok: bool


@dataclass
class GroupRun:
    name: str
    error: str | None = None
    ms: int = 0
    seen: list[tuple[str, Item]] = dataclasses.field(default_factory=list)  # (size before rules)


# --- folders and files -------------------------------------------------------------------------


def inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def refuse_unsafe(path: Path, what: str, data_dir: Path) -> None:
    resolved = path.resolve()
    if any((p / ".git").exists() for p in (resolved, *resolved.parents)):
        raise SystemExit(f"{what} {path} is inside a Git working copy. Use a folder outside it.")
    if inside(resolved, data_dir) or inside(data_dir, resolved):
        raise SystemExit(f"{what} {path} is the data folder or inside it. Use another folder.")


def find_groups(photos: Path) -> list[Group]:
    """A file is one photo group; a folder inside `photos` is one group of its files."""

    def pictures(files) -> list[Path]:
        return sorted(
            f for f in files if f.is_file() and f.suffix.lower() in SUFFIXES
            and not f.name.startswith(".")
        )  # fmt: skip

    groups = []
    for entry in sorted(photos.iterdir()):
        if entry.name.startswith("."):
            continue
        files = pictures(entry.iterdir()) if entry.is_dir() else pictures([entry])
        if files:
            groups.append(Group(entry.name, files))
    return groups


def write_blank_answers(path: Path, groups: list[Group]) -> None:
    try:
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(COLUMNS)
            writer.writerows([g.name] for g in groups)
    except OSError:
        raise SystemExit(f"Could not write {path}. {WRITABLE}") from None


def read_answers(path: Path, groups: list[Group]) -> dict[str, list[Answer]]:
    known = {g.name for g in groups}
    out: dict[str, list[Answer]] = {g.name: [] for g in groups}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise SystemExit(f"{path} must be saved as a UTF-8 CSV file.") from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if reader.fieldnames != COLUMNS:
        raise SystemExit(f"{path} must start with the columns {','.join(COLUMNS)}.")
    for n, row in enumerate(reader, 2):
        photo, name = (row["photo"] or "").strip(), (row["name"] or "").strip()
        if not photo and not name:
            continue
        if photo not in known:
            raise SystemExit(f"{path} line {n}: no photo or folder called {photo!r}.")
        if not name:
            continue  # a row left blank: nothing to find in this photo yet
        try:
            quantity = int((row["quantity"] or "").strip() or 1)
        except ValueError:
            raise SystemExit(f"{path} line {n}: quantity must be a whole number.") from None
        names = [a.strip() for a in name.split("|") if a.strip()]
        out[photo].append(
            Answer(
                names,
                (row["maker"] or "").strip(),
                (row["model"] or "").strip(),
                (row["size"] or "").strip(),
                quantity,
            )  # fmt: skip
        )
    if not any(out.values()):
        raise SystemExit(f"Fill in {path} first: no photo has a name yet.")
    return out


def load_views(groups: list[Group], work: Path) -> dict[str, Loaded]:
    """The view and thumbnail the app would make for each file."""
    loaded = {}
    for g, group in enumerate(groups):
        views, thumbs, ok = [], [], True
        for n, orig in enumerate(group.files):
            view, thumb = work / f"{g}-{n}-view.jpg", work / f"{g}-{n}-thumb.jpg"
            if make_pictures(orig, view, thumb) is None:
                ok = False
                break
            views.append((str(n), view.read_bytes()))
            thumbs.append(thumb.read_bytes())
        loaded[group.name] = Loaded(views, thumbs, ok)
    return loaded


# --- services ----------------------------------------------------------------------------------


def choose_providers(values, wanted: list[str]) -> list[Provider]:
    """`wanted` are "service=model". None given: the service and model chosen in Settings."""
    pairs: list[tuple[str, str]] = []
    for spec in wanted:
        service, _, model = spec.partition("=")
        if service not in SERVICES or not model:
            raise SystemExit(f"--model {spec!r}: use service=model, service one of {SERVICES}.")
        pairs.append((service, model))
    if not pairs:
        if not values.ai_provider or not values.ai_model:
            raise SystemExit("No AI service is chosen in Settings. Pass --model service=model.")
        pairs = [(values.ai_provider, values.ai_model)]
    out: list[Provider] = []
    for service, model in dict.fromkeys(pairs):
        chosen = dataclasses.replace(values, ai_provider=service, ai_model=model)
        provider = provider_for(chosen)
        if provider is None:
            raise SystemExit(f"No saved key or address for {service} in Settings.")
        out.append(provider)
    return out


def dollars(value: int | None) -> str:
    return "price unknown" if value is None else f"${value / 1e6:.4f}"


def most_it_can_cost(
    provider: Provider, loaded: dict[str, Loaded], prices: dict, text: str | None = None
) -> int | None:
    """The most one pass over the photos can cost: each group's input twice (one retry) and the
    output room of both calls. None when the model has no price."""
    rate = lookup(provider.name, provider.model, prices)
    if rate is None:
        return None
    prompt, _ = build([], text=text)  # the saved words: what the run really sends
    spec = Recognised.model_json_schema()
    total = 0
    for item in loaded.values():
        if item.ok:
            images = [label(n, prepare(v, provider)) for n, (_, v) in enumerate(item.views, 1)]
            total += micro(2 * bound(provider, images, prompt, spec), 0, rate)
            total += micro(0, MAX_OUTPUT + MAX_OUTPUT_AFTER_CUT, rate)
    return total


# --- scoring -----------------------------------------------------------------------------------


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def same_size(a: str, b: str) -> bool:
    def squash(s: str) -> str:
        return re.sub(r"\s+", "", s.lower().replace("×", "x"))

    return squash(a) == squash(b)


def name_right(answer: Answer, item: Item) -> bool:
    got = norm(item.name)
    return any(want and (want in got or got in want) for want in map(norm, answer.names))


def same_thing(answer: Answer, item: Item) -> bool:
    """A name that is not right but the model number or size says it is the same thing."""
    if answer.model and norm(answer.model) == norm(item.model_number):
        return True
    words = {w for n in answer.names for w in norm(n).split() if len(w) > 2}
    if answer.size and item.size and same_size(answer.size, item.size):
        return bool(words & set(norm(item.name).split()))
    return False


def match(expected: list[Answer], seen: list[tuple[str, Item]]) -> list[tuple[int, int, bool]]:
    """(answer, found, name right). Names first, then the looser test on what is left."""
    taken: set[int] = set()
    pairs: list[tuple[int, int, bool]] = []
    for right, test in ((True, name_right), (False, same_thing)):
        for a, answer in enumerate(expected):
            if any(p[0] == a for p in pairs):
                continue
            for s, (_, item) in enumerate(seen):
                if s not in taken and test(answer, item):
                    taken.add(s)
                    pairs.append((a, s, right))
                    break
    return pairs


def field_counts(c: Counter, key: str, want: str, got: str) -> None:
    if want:
        c[f"{key}_right" if norm(want) == norm(got) else f"{key}_missed" if not got else
          f"{key}_wrong"] += 1  # fmt: skip
    elif got:
        c[f"{key}_wrong"] += 1  # filled in where there is nothing to read


def size_counts(c: Counter, when: str, want: str, got: str) -> None:
    if got:
        c[f"size_{'read' if want and same_size(want, got) else 'wrong'}_{when}"] += 1
    elif want:
        c[f"size_missed_{when}"] += 1


def score_group(expected: list[Answer], seen: list[tuple[str, Item]]) -> Counter:
    c: Counter = Counter()
    pairs = match(expected, seen)
    c["expected"], c["found"] = len(expected), len(pairs)
    c["missed"], c["extra"] = len(expected) - len(pairs), len(seen) - len(pairs)
    by_found = {s: (a, right) for a, s, right in pairs}
    for s, (raw_size, item) in enumerate(seen):
        answer, right = (expected[by_found[s][0]], by_found[s][1]) if s in by_found else (None, 0)
        want = answer.size if answer else ""
        size_counts(c, "before", want, raw_size)
        size_counts(c, "after", want, item.size)
        c["items_seen"] += 1
        c["boxes_usable"] += item.box is not None
        if answer:
            c["names_right"] += bool(right)
            c["quantity_right"] += answer.quantity == item.quantity
            field_counts(c, "maker", answer.maker, item.manufacturer)
            field_counts(c, "model", answer.model, item.model_number)
            field_counts(c, "serial", "", item.serial_number)
        else:
            c["extra_with_text"] += bool(item.manufacturer or item.model_number)
    return c


def summarise(
    provider: Provider, runs: list[GroupRun], answers, cost: tuple[int, bool], files: dict[str, int]
) -> dict:
    c: Counter = Counter()
    errors: Counter = Counter()
    times = []
    for run in runs:
        c.update(score_group(answers[run.name], run.seen))
        if run.error:
            errors[run.error] += 1
        else:
            times.append(run.ms)
    if not any(run.error is None for run in runs):
        times = []
    micro_cost, priced = cost
    sent = sum(files[r.name] for r in runs if r.error != "unreadable_photo")
    per_photo = micro_cost / 1e6 / sent if sent and priced else None
    median = round(statistics.median(times)) if times else None

    def size(when: str) -> dict:
        return {k: c[f"size_{k}_{when}"] for k in ("read", "missed", "wrong")}

    def trio(key: str) -> dict:
        return {k: c[f"{key}_{k}"] for k in ("right", "wrong", "missed")}

    summary = {
        "provider": provider.name,
        "model": provider.model,
        "photos": sum(files[r.name] for r in runs),
        "groups": len(runs),
        "items": {k: c[k] for k in ("expected", "found", "missed", "extra")},
        "names_right": c["names_right"],
        "makers": trio("maker"),
        "models_no": trio("model"),
        "serials_wrongly_filled": c["serial_wrong"],
        "size": {"before_rules": size("before"), "after_rules": size("after")},
        "quantity_right": c["quantity_right"],
        "boxes": {"usable": c["boxes_usable"], "items": c["items_seen"]},
        "time": {"median_ms": median, "slowest_ms": max(times) if times else None},
        "cost": {
            "real_usd": micro_cost / 1e6 if priced else None,
            "per_photo_usd": per_photo,
            "per_100_photos_usd": None if per_photo is None else per_photo * 100,
        },
        "errors": dict(errors),
    }
    expected = c["expected"]
    summary["passed"] = bool(
        expected
        and c["size_wrong_after"] == 0
        and c["found"] / expected >= PASS_FOUND
        and c["names_right"] / expected >= PASS_NAMES
        and median is not None
        and median < PASS_MEDIAN_MS
    )
    return summary


# --- running -----------------------------------------------------------------------------------


async def run_model(ai: Ai, loaded: dict[str, Loaded]) -> list[GroupRun]:
    runs = []
    for name, item in loaded.items():
        run = GroupRun(name)
        runs.append(run)
        if not item.ok:
            run.error = "unreadable_photo"
            continue
        started = time.monotonic()
        try:
            pairs = await read_pairs(
                ai, item.views, [], person_id=None, group_id=None, task=TASK
            )  # no tags are sent
            run.seen = [(f.size, it) for f, it in pairs]
        except AiError as exc:
            run.error = exc.kind
        except Paused as exc:
            run.error = exc.reason
        except Exception:  # noqa: BLE001 - one bad group must not stop the rest; never say why
            run.error = "other"
        run.ms = round((time.monotonic() - started) * 1000)
    return runs


async def spent(db: Database, after: int) -> dict[tuple[str, str], tuple[int, bool]]:
    rows = await db.fetchall(
        "SELECT provider, model, COALESCE(SUM(cost_micro), 0) AS c, "
        "COALESCE(SUM(1 - priced), 0) AS unpriced FROM ai_usage "
        "WHERE task = ? AND id > ? GROUP BY provider, model",
        (TASK, after),
    )
    return {(r["provider"], r["model"]): (r["c"], r["unpriced"] == 0) for r in rows}


async def open_database(data_dir: Path) -> tuple[Database, SettingsStore]:
    path = data_dir / "whatsit.db"
    if not path.is_file():
        raise SystemExit(f"No database at {path}. Check --data-dir.")
    try:
        db = await Database.open(path, migrate=False)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    try:
        rows = await db.fetchall("SELECT value FROM settings WHERE encrypted = 1 LIMIT 1")
        box = SecretBox.open(data_dir, has_secrets=bool(rows))
        for row in rows:
            box.verify(row["value"])
        return db, await SettingsStore.load(db, box)
    except BaseException:
        await db.close()
        raise


async def run(
    *,
    photos: Path,
    out: Path,
    data_dir: Path,
    models: list[str],
    yes: bool = False,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
) -> int:
    photos, out = Path(photos), Path(out)
    if not photos.is_dir():
        raise SystemExit(f"No folder at {photos}.")
    refuse_unsafe(photos, "The photos folder", data_dir)
    refuse_unsafe(out, "The results folder", data_dir)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise SystemExit(f"{out} must be an empty folder.")
    groups = find_groups(photos)
    if not groups:
        raise SystemExit(f"No photos found in {photos}.")
    csv_path = photos / "answers.csv"
    if not csv_path.is_file():
        write_blank_answers(csv_path, groups)
        say(f"Wrote {csv_path}. Fill in what each photo shows, then run this again.")
        return 1
    answers = read_answers(csv_path, groups)
    db, store = await open_database(data_dir)
    try:
        return await _run_checked(db, store, groups, answers, photos, out, models, yes, ask, say)
    finally:
        await db.close()


async def _run_checked(db, store, groups, answers, photos, out, models, yes, ask, say) -> int:
    values = store.get()
    providers = choose_providers(values, models)
    prompts = await PromptStore.load(db)
    words = prompts.text("recognise")
    with tempfile.TemporaryDirectory() as work:
        loaded = await asyncio.to_thread(load_views, groups, Path(work))
        costs = [await asyncio.to_thread(most_it_can_cost, p, loaded, values.ai_prices, words)
                 for p in providers]  # fmt: skip
    say(f"{sum(len(g.files) for g in groups)} photos in {len(groups)} groups will be sent to:")
    for provider, cost in zip(providers, costs, strict=True):
        say(f"  {provider.name} {provider.model}: at most {dollars(cost)}")
    if all(c is not None for c in costs):
        say(f"At most {dollars(sum(costs))} in all. It counts towards the monthly limit.")
    if not yes and ask("Send them? [y/N] ").strip().lower() not in ("y", "yes"):
        say("Nothing was sent.")
        return 1
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise SystemExit(f"Could not create {out}. {WRITABLE}") from None
    row = await db.fetchone("SELECT COALESCE(MAX(id), 0) AS m FROM ai_usage")
    spending = Spending(db, store)
    prompts = await PromptStore.load(db)
    all_runs = await asyncio.gather(
        *(
            run_model(Ai(spending, store, provider_for=lambda _v, p=p: p, prompts=prompts), loaded)
            for p in providers
        )
    )
    paid = await spent(db, row["m"])
    files = {g.name: len(g.files) for g in groups}
    summaries = [
        summarise(p, runs, answers, paid.get((p.name, p.model), (0, True)), files)
        for p, runs in zip(providers, all_runs, strict=True)
    ]
    try:
        write_results(out, summaries, groups, answers, loaded, providers, all_runs)
    except OSError:
        raise SystemExit(f"Could not write in {out}. {WRITABLE}") from None
    for s in summaries:
        say(f"  {s['provider']} {s['model']}: {'pass' if s['passed'] else 'fail'}")
    if not any(s["passed"] for s in summaries):
        say("No model passed. Stop before the next step and rethink, as the overview says.")
    say(f"Results are in {out} (report.html and results.json).")
    return 0


# --- files and report --------------------------------------------------------------------------


def item_json(raw_size: str, item: Item) -> dict:
    return {
        "name": item.name, "manufacturer": item.manufacturer, "model_number": item.model_number,
        "serial_number": item.serial_number, "size": item.size, "size_before_rules": raw_size,
        "quantity": item.quantity, "checks": item.checks, "photo": item.photo_id,
        "box": list(item.box) if item.box else None,
    }  # fmt: skip


def write_results(out, summaries, groups, answers, loaded, providers, all_runs) -> None:
    photos = [
        {
            "photo": g.name,
            "answers": [dataclasses.asdict(a) for a in answers[g.name]],
            "models": {
                f"{p.name} {p.model}": {
                    "error": run.error,
                    "ms": run.ms,
                    "items": [item_json(*s) for s in run.seen],
                }
                for p, runs in zip(providers, all_runs, strict=True)
                for run in runs
                if run.name == g.name
            },
        }
        for g in groups
    ]
    (out / "results.json").write_text(
        json.dumps({"models": summaries, "photos": photos}, indent=2), encoding="utf-8"
    )
    (out / "report.html").write_text(
        render(summaries, groups, answers, loaded, providers, all_runs), encoding="utf-8"
    )


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


def ratio(part: int, whole: int) -> str:
    return f"{part}/{whole}"


def seconds(ms: int | None) -> str:
    return "-" if ms is None else f"{ms / 1000:.1f} s"


def money(value: float | None) -> str:
    return "unknown" if value is None else f"${value:.4f}"


def table(summaries: list[dict]) -> str:
    head = ["Model", "Found / missed / extra", "Names right", "Maker / model right (wrong)",
            "Size read / missed / wrong, AI alone", "Size read / missed / wrong, after our rules",
            "Quantity right", "Boxes usable", "Median / slowest", "Cost per 100 photos",
            "Errors", "Result"]  # fmt: skip
    rows = []
    for s in summaries:
        i, b, a = s["items"], s["size"]["before_rules"], s["size"]["after_rules"]
        errors = ", ".join(f"{k}: {v}" for k, v in s["errors"].items()) or "none"
        cells = [
            f"{s['provider']} {s['model']}",
            f"{i['found']} / {i['missed']} / {i['extra']} of {i['expected']}",
            ratio(s["names_right"], i["expected"]),
            f"{s['makers']['right']} ({s['makers']['wrong']}) / "
            f"{s['models_no']['right']} ({s['models_no']['wrong']}); "
            f"serials wrongly filled {s['serials_wrongly_filled']}",
            f"{b['read']} / {b['missed']} / {b['wrong']}",
            f"{a['read']} / {a['missed']} / {a['wrong']}",
            ratio(s["quantity_right"], i["expected"]),
            ratio(s["boxes"]["usable"], s["boxes"]["items"]),
            f"{seconds(s['time']['median_ms'])} / {seconds(s['time']['slowest_ms'])}",
            money(s["cost"]["per_100_photos_usd"]),
            errors,
            "PASS" if s["passed"] else "FAIL",
        ]
        rows.append("<tr>" + "".join(f"<td>{e(c)}</td>" for c in cells) + "</tr>")
    heads = "".join(f"<th>{e(h)}</th>" for h in head)
    return f"<table><tr>{heads}</tr>{''.join(rows)}</table>"


def photo_section(g: Group, answers, loaded, providers, all_runs) -> str:
    thumbs = loaded[g.name].thumbs
    wanted = "".join(
        "<li>{}</li>".format(
            e(" | ".join(a.names))
            + e(f" - {a.maker} {a.model}, size {a.size or 'none'}, quantity {a.quantity}")
        )
        for a in answers[g.name]
    )
    parts = [f"<section><h2>{e(g.name)}</h2><div class=side><div><h3>Your answers</h3>"
             f"<ul>{wanted or '<li>nothing</li>'}</ul></div>"]  # fmt: skip
    for p, runs in zip(providers, all_runs, strict=True):
        run = next(r for r in runs if r.name == g.name)
        found = "".join(
            f"<li>{n}. {e(it.name)} - {e(it.manufacturer)} {e(it.model_number)} "
            f"{e(it.serial_number)}, size {e(it.size or 'none')} (AI alone: "
            f"{e(raw or 'none')}), quantity {it.quantity}</li>"
            for n, (raw, it) in enumerate(run.seen, 1)
        )
        shots = []
        for n, data in enumerate(thumbs):
            boxes = "".join(
                f"<i style='left:{b[0] * 100:.2f}%;top:{b[1] * 100:.2f}%;"
                f"width:{b[2] * 100:.2f}%;height:{b[3] * 100:.2f}%'>{k}</i>"
                for k, (_, it) in enumerate(run.seen, 1)
                if (b := it.box) and it.photo_id == str(n)
            )
            uri = base64.b64encode(data).decode()
            shots.append(
                f"<div class=shot><img alt='' src='data:image/jpeg;base64,{uri}'>{boxes}</div>"
            )
        problem = f"<p class=bad>Error: {e(run.error)}</p>" if run.error else ""
        parts.append(
            f"<div><h3>{e(p.name)} {e(p.model)}</h3>{problem}{''.join(shots)}<ol>{found}</ol></div>"
        )
    return "".join(parts) + "</div></section>"


def render(summaries, groups, answers, loaded, providers, all_runs) -> str:
    body = "".join(photo_section(g, answers, loaded, providers, all_runs) for g in groups)
    return f"""<!doctype html><html lang=en><meta charset=utf-8>
<title>Photo check</title>
<style>
body{{font:14px system-ui,sans-serif;margin:1.5rem;color:#111}}
table{{border-collapse:collapse}} td,th{{border:1px solid #999;padding:.3rem .5rem;text-align:left}}
.side{{display:flex;gap:1.5rem;flex-wrap:wrap;align-items:flex-start}}
.shot{{position:relative;display:inline-block;margin:.2rem}}
.shot img{{display:block;max-width:320px}}
.shot i{{position:absolute;border:2px solid #d22;color:#d22;font-style:normal;font-weight:bold}}
.bad{{color:#b00}} section{{margin-top:2rem}}
</style>
<h1>Photo check</h1>{table(summaries)}{body}</html>
"""
