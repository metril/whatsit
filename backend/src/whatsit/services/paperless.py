from whatsit.services import Checked, CheckFailed, fail, get_json

NAME = "Paperless-ngx"


async def check(url: str, token: str) -> Checked:
    try:
        data = await get_json(
            f"{url}/api/ui_settings/",
            name=NAME,
            credential="token",
            headers={
                "Authorization": f"Token {token}",
                "Accept": "application/json; version=10",
            },
        )
    except CheckFailed as exc:
        return fail(str(exc))
    user = data.get("user") if isinstance(data, dict) else None
    account = user.get("username") if isinstance(user, dict) else None
    if not isinstance(account, str) or not account:
        return fail(f"That address is not a {NAME} server.")
    return Checked(ok=True, message=f"Connected to {NAME} as {account}.", account=account)
