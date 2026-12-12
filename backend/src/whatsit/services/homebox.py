import re

from whatsit.services import Checked, CheckFailed, get_json, guarded, wrong_server

NAME = "Homebox"
MINIMUM = (0, 27, 0)
# Digits are bounded so a hostile version string cannot make int() raise.
_VERSION = re.compile(r"^v?([0-9]{1,9})\.([0-9]{1,9})(?:\.([0-9]{1,9}))?(?![0-9])(.*)$", re.S)


def _show(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def parse_version(raw: object) -> tuple[tuple[int, int, int], bool] | None:
    """(numbers, is_pre_release), or None when it cannot be read: "v0.27.1", "0.27.0-rc.1"."""
    match = _VERSION.match(raw.strip()) if isinstance(raw, str) else None
    if not match:
        return None
    major, minor, patch, rest = match.groups()
    numbers = (int(major), int(minor), int(patch or 0))
    return numbers, bool(rest) and not rest.startswith("+")


def _old(raw: object) -> str | None:
    parsed = parse_version(raw)
    if parsed is None:
        return f"Could not tell the {NAME} version. {_show(MINIMUM)} or later is needed."
    numbers, pre = parsed
    # A pre-release of the minimum is older than the minimum.
    if numbers < MINIMUM or (numbers == MINIMUM and pre):
        found = _show(numbers) + (" (pre-release)" if pre else "")
        return f"{NAME} {found} is too old. Version {_show(MINIMUM)} or later is needed."
    return None


async def check(url: str, token: str) -> Checked:
    return await guarded(NAME, lambda: _check(url, token))


async def _check(url: str, token: str) -> Checked:
    status = await get_json(f"{url}/api/v1/status", name=NAME, credential="token")
    build = status.get("build") if isinstance(status, dict) else None
    if not isinstance(build, dict):
        raise wrong_server(NAME)
    if problem := _old(build.get("version")):
        raise CheckFailed(problem)
    me = await get_json(
        f"{url}/api/v1/users/self",
        name=NAME,
        credential="token",
        headers={"Authorization": f"Bearer {token}"},
        # Homebox answers this for a good key whose default collection was deleted.
        forbidden="Homebox accepted the key, but your default collection no longer exists. "
        "Choose another default in Homebox, then try again.",
    )
    item = me.get("item") if isinstance(me, dict) else None
    account = (item.get("name") or item.get("email")) if isinstance(item, dict) else None
    if not isinstance(account, str) or not account:
        raise wrong_server(NAME)
    return Checked(ok=True, message=f"Connected to {NAME} as {account}.", account=account)
