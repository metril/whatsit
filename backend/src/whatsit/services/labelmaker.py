from whatsit.services import Checked, get_json, guarded, wrong_server

NAME = "the label maker"


async def check(url: str, key: str) -> Checked:
    return await guarded(NAME, lambda: _check(url, key))


async def _check(url: str, key: str) -> Checked:
    data = await get_json(
        f"{url}/api/v1/label-types",
        name=NAME,
        credential="key",
        headers={"Authorization": f"Bearer {key}"},
    )
    # Documented: a non-empty array of label types, each with a string `type`.
    if not (
        isinstance(data, list)
        and data
        and all(isinstance(t, dict) and isinstance(t.get("type"), str) for t in data)
    ):
        raise wrong_server(NAME)
    return Checked(ok=True, message=f"Connected to {NAME}.")
