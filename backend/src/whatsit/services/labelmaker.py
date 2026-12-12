from whatsit.schemas import TestResult
from whatsit.services import CheckFailed, get_json

NAME = "Label maker"


async def check(url: str, key: str) -> TestResult:
    try:
        await get_json(
            f"{url}/api/v1/label-types",
            name=NAME,
            credential="key",
            headers={"Authorization": f"Bearer {key}"},
        )
    except CheckFailed as exc:
        return TestResult(ok=False, message=str(exc))
    return TestResult(ok=True, message=f"Connected to {NAME}.")
