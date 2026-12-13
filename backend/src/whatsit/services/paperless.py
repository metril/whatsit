from whatsit.paperless_client import VERSION_HEADER
from whatsit.services import Checked, get_json, guarded, wrong_server

NAME = "Paperless-ngx"
FORBIDDEN = (
    "Paperless refused this account. Give it permission to view UI settings, documents, tags, "
    "document types and correspondents."
)


async def check(url: str, token: str) -> Checked:
    return await guarded(NAME, lambda: _check(url, token))


async def _check(url: str, token: str) -> Checked:
    data = await get_json(
        f"{url}/api/ui_settings/",
        name=NAME,
        credential="token",
        forbidden=FORBIDDEN,
        headers={"Authorization": f"Token {token}", "Accept": VERSION_HEADER},
    )
    user = data.get("user") if isinstance(data, dict) else None
    account = user.get("username") if isinstance(user, dict) else None
    if not isinstance(account, str) or not account:
        raise wrong_server(NAME)
    return Checked(ok=True, message=f"Connected to {NAME} as {account}.", account=account)
