from whatsit.schemas import TestResult
from whatsit.services import CheckFailed, get_json
from whatsit.settings import SettingsValues

NAMES = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "gemini": "Gemini",
    "ollama": "Ollama",
    "openai_compat": "OpenAI-compatible server",
}
ANTHROPIC_VERSION = "2026-10-21"  # the header value the current Anthropic SDK sends
MAX_PAGES = 20  # a server that never ends its list must not hold the request open


def _ids(items: object, field: str = "id") -> list[str]:
    found = (i.get(field) for i in items if isinstance(i, dict)) if isinstance(items, list) else ()
    return [i for i in found if isinstance(i, str)]


async def _anthropic(key: str) -> list[str]:
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    ids: list[str] = []
    params = {"limit": "1000"}
    for _ in range(MAX_PAGES):
        page = await get_json(
            "https://api.anthropic.com/v1/models",
            name=NAMES["anthropic"], credential="key", headers=headers, params=params,
        )  # fmt: skip
        page = page if isinstance(page, dict) else {}
        ids += _ids(page.get("data"))
        last = page.get("last_id")
        if page.get("has_more") is not True or not isinstance(last, str):
            break
        params = {"limit": "1000", "after_id": last}
    return ids


async def _openai_style(name: str, url: str, key: str | None) -> list[str]:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = await get_json(url, name=name, credential="key", headers=headers)
    return _ids(data.get("data") if isinstance(data, dict) else None)


async def _gemini(key: str) -> list[str]:
    ids: list[str] = []
    params = {"pageSize": "1000"}
    for _ in range(MAX_PAGES):
        page = await get_json(
            "https://generativelanguage.googleapis.com/v1beta/models",
            name=NAMES["gemini"], credential="key", headers={"x-goog-api-key": key}, params=params,
        )  # fmt: skip
        page = page if isinstance(page, dict) else {}
        for m in page.get("models") or []:
            # The API says which models can chat; embedding-only models are left out.
            if isinstance(m, dict) and "generateContent" in (
                m.get("supportedGenerationMethods") or []
            ):
                name = m.get("name")
                if isinstance(name, str):
                    ids.append(name.removeprefix("models/"))
        token = page.get("nextPageToken")
        if not isinstance(token, str) or not token:
            break
        params = {"pageSize": "1000", "pageToken": token}
    return ids


async def _ollama(url: str) -> list[str]:
    data = await get_json(f"{url}/api/tags", name=NAMES["ollama"], credential="key")
    ids = []
    for m in (data.get("models") if isinstance(data, dict) else None) or []:
        if not isinstance(m, dict):
            continue
        caps = m.get("capabilities")
        # Older servers send no capabilities: keep those. Embedding-only models say so.
        if isinstance(caps, list) and caps and "completion" not in caps:
            continue
        name = m.get("name") or m.get("model")
        if isinstance(name, str):
            ids.append(name)
    return ids


def _missing(service: str, v: SettingsValues) -> str | None:
    needs = {
        "anthropic": (v.anthropic_key, "Save an Anthropic API key first."),
        "openai": (v.openai_key, "Save an OpenAI API key first."),
        "gemini": (v.gemini_key, "Save a Gemini API key first."),
        "ollama": (v.ollama_url, "Save the Ollama address first."),
        "openai_compat": (v.compat_url, "Save the OpenAI-compatible server address first."),
    }
    value, message = needs[service]
    return None if value else message


async def check(service: str, v: SettingsValues) -> TestResult:
    if problem := _missing(service, v):
        return TestResult(ok=False, message=problem)
    try:
        match service:
            case "anthropic":
                ids = await _anthropic(v.anthropic_key)
            case "openai":
                ids = await _openai_style(
                    NAMES[service], "https://api.openai.com/v1/models", v.openai_key
                )
            case "gemini":
                ids = await _gemini(v.gemini_key)
            case "ollama":
                ids = await _ollama(v.ollama_url)
            case _:
                ids = await _openai_style(NAMES[service], f"{v.compat_url}/models", v.compat_key)
    except CheckFailed as exc:
        return TestResult(ok=False, message=str(exc))
    models = sorted(set(ids))
    note = "" if models else " It lists no models."
    return TestResult(ok=True, message=f"Connected to {NAMES[service]}.{note}", models=models)
