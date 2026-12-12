import re

from whatsit.services import Checked, CheckFailed, fail, get_json

NAME = "Homebox"
MINIMUM = (0, 27, 0)
_VERSION = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(.*)$")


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
    try:
        status = await get_json(f"{url}/api/v1/status", name=NAME, credential="token")
        build = status.get("build") if isinstance(status, dict) else None
        if not isinstance(build, dict):
            raise CheckFailed(f"That address is not a {NAME} server.")
        if problem := _old(build.get("version")):
            return fail(problem)
        me = await get_json(
            f"{url}/api/v1/users/self",
            name=NAME,
            credential="token",
            headers={"Authorization": f"Bearer {token}"},
        )
    except CheckFailed as exc:
        return fail(str(exc))
    item = me.get("item") if isinstance(me, dict) else None
    account = (item.get("name") or item.get("email")) if isinstance(item, dict) else None
    if not isinstance(account, str) or not account:
        return fail(f"That address is not a {NAME} server.")
    return Checked(ok=True, message=f"Connected to {NAME} as {account}.", account=account)
