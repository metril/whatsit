from whatsit.services import MAX_LIST_BYTES, Checked, get_json, guarded, wrong_server
from whatsit.settings import SettingsValues

NAMES = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "gemini": "Gemini",
    "ollama": "Ollama",
    "openai_compat": "your OpenAI-compatible server",
}
ANTHROPIC_VERSION = "2026-10-21"  # the header value the official SDKs send
MAX_PAGES = 20  # a server that never ends its list must not keep us paging


def _ids(items: list, field: str = "id") -> list[str]:
    return [i[field] for i in items if isinstance(i, dict) and isinstance(i.get(field), str)]


def _listed(page: object, key: str, name: str) -> list:
    """The documented container: an object whose `key` is a list."""
    items = page.get(key) if isinstance(page, dict) else None
    if not isinstance(items, list):
        raise wrong_server(name)
    return items


async def _anthropic(key: str) -> list[str]:
    name = NAMES["anthropic"]
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    ids: list[str] = []
    params = {"limit": "1000"}
    for _ in range(MAX_PAGES):
        page = await get_json(
            "https://api.anthropic.com/v1/models",
            name=name, credential="key", headers=headers, params=params,
            max_bytes=MAX_LIST_BYTES,
        )  # fmt: skip
        ids += _ids(_listed(page, "data", name))
        last = page.get("last_id")
        if page.get("has_more") is not True or not isinstance(last, str):
            break
        params = {"limit": "1000", "after_id": last}
    return ids


async def _openai_style(name: str, url: str, key: str | None, *, bare: bool = False) -> list[str]:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = await get_json(
        url, name=name, credential="key", headers=headers, max_bytes=MAX_LIST_BYTES
    )
    if bare and isinstance(data, list):
        # Some compatible servers answer with the array itself; an empty one proves nothing.
        ids = _ids(data)
        if not data or len(ids) != len(data):
            raise wrong_server(name)
        return ids
    return _ids(_listed(data, "data", name))


async def _gemini(key: str) -> list[str]:
    name = NAMES["gemini"]
    ids: list[str] = []
    params = {"pageSize": "1000"}
    for _ in range(MAX_PAGES):
        page = await get_json(
            "https://generativelanguage.googleapis.com/v1beta/models",
            name=name, credential="key", headers={"x-goog-api-key": key}, params=params,
            max_bytes=MAX_LIST_BYTES,
        )  # fmt: skip
        # Google leaves `models` out of an empty answer, so {} is valid; an error object is not.
        if not isinstance(page, dict) or "error" in page:
            raise wrong_server(name)
        models = page.get("models", [])
        if not isinstance(models, list):
            raise wrong_server(name)
        for m in models:
            methods = m.get("supportedGenerationMethods") if isinstance(m, dict) else None
            # The API says which models can chat; embedding-only models are left out.
            if isinstance(methods, list) and "generateContent" in methods:
                full = m.get("name")
                if isinstance(full, str):
                    ids.append(full.removeprefix("models/"))
        token = page.get("nextPageToken")
        if not isinstance(token, str) or not token:
            break
        params = {"pageSize": "1000", "pageToken": token}
    return ids


async def _ollama(url: str) -> list[str]:
    name = NAMES["ollama"]
    data = await get_json(f"{url}/api/tags", name=name, credential="key", max_bytes=MAX_LIST_BYTES)
    ids = []
    for m in _listed(data, "models", name):
        if not isinstance(m, dict):
            continue
        caps = m.get("capabilities")
        # Older servers send no capabilities: keep those. Embedding-only models say so.
        if isinstance(caps, list) and caps and "completion" not in caps:
            continue
        found = m.get("name") or m.get("model")
        if isinstance(found, str):
            ids.append(found)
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


async def check(service: str, v: SettingsValues) -> Checked:
    if problem := _missing(service, v):
        return Checked(ok=False, message=problem)
    name = NAMES[service]

    async def work() -> Checked:
        match service:
            case "anthropic":
                ids = await _anthropic(v.anthropic_key)
            case "openai":
                url = "https://api.openai.com/v1/models"
                ids = await _openai_style(name, url, v.openai_key)
            case "gemini":
                ids = await _gemini(v.gemini_key)
            case "ollama":
                ids = await _ollama(v.ollama_url)
            case _:
                ids = await _openai_style(name, f"{v.compat_url}/models", v.compat_key, bare=True)
        models = sorted(set(ids))
        note = "" if models else " It lists no models."
        return Checked(ok=True, message=f"Connected to {name}.{note}", models=models)

    return await guarded(name, work)
