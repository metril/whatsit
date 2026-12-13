"""The label maker's API. Its key never goes into an error."""

import asyncio
import base64
import binascii
from dataclasses import dataclass
from typing import Any

from whatsit.labels.schema import RenderWarning, Tape
from whatsit.services import MAX_LIST_BYTES, SendFailed, parse_json, send

NAME = "the label maker"
TIMEOUT_S = 10.0
MAX_LABELS = 100
STATES = {"queued", "printing", "done", "failed", "canceled"}
TURNED_DOWN = "The label maker turned the key down. Ask an admin."
ODD = "The label maker sent something unexpected."


class LabelMakerError(Exception):
    """Unreachable, 5xx, not JSON. The text is ours. `sent` is False only when nothing can have
    reached the label maker."""

    def __init__(self, message: str, *, sent: bool = True) -> None:
        super().__init__(message)
        self.sent = sent


class Rejected(Exception):
    """The label maker refused the design (422 invalid_design)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Preview:
    png: bytes
    warnings: list[RenderWarning]


class LabelMaker:
    def __init__(self, url: str, key: str) -> None:
        self._base = f"{url.rstrip('/')}/api/v1"
        self._key = key

    async def types(self, timeout: float | None = None) -> set[str]:
        data = await self._call("GET", "/label-types", timeout=timeout)
        try:
            return {t["type"] for t in data if isinstance(t["type"], str)}
        except (TypeError, KeyError):
            raise LabelMakerError(ODD) from None

    async def tapes(self) -> list[Tape]:
        data = await self._call("GET", "/tapes")
        try:
            return [Tape(width_mm=t["nominal_mm"], family=t["family"]) for t in data]
        except (TypeError, KeyError, ValueError):
            raise LabelMakerError(ODD) from None

    async def preview(self, definition: dict, timeout: float | None = None) -> Preview:
        data = await self._call(
            "POST", "/render/preview", {"definition": definition, "scale": 2}, timeout=timeout
        )
        try:
            png = base64.b64decode(data["png_b64"], validate=True)
            warnings = [
                RenderWarning(code=w["code"], severity=w["severity"], message=w["message"])
                for w in data.get("warnings", [])
            ]
        except (TypeError, KeyError, ValueError, binascii.Error):
            raise LabelMakerError(ODD) from None
        return Preview(png=png, warnings=warnings)

    async def print(self, definitions: list[dict]) -> str:
        if not 1 <= len(definitions) <= MAX_LABELS:
            raise ValueError(f"print takes 1 to {MAX_LABELS} labels")
        data = await self._call("POST", "/print", {"labels": definitions})
        job_id = data.get("job_id") if isinstance(data, dict) else None
        if not isinstance(job_id, str) or not job_id:
            raise LabelMakerError(ODD)
        return job_id

    async def job(self, job_id: str) -> str:
        data = await self._call("GET", f"/print/jobs/{job_id}")
        status = data.get("status") if isinstance(data, dict) else None
        if status not in STATES:
            raise LabelMakerError(ODD)
        return status

    async def _call(
        self, method: str, path: str, body: Any = None, *, timeout: float | None = None
    ) -> Any:
        try:
            status, raw = await send(
                method,
                f"{self._base}{path}",
                name=NAME,
                credential="key",
                headers={"Authorization": f"Bearer {self._key}"},
                json=body,
                timeout=TIMEOUT_S if timeout is None else min(timeout, TIMEOUT_S),
                max_bytes=MAX_LIST_BYTES,
            )
        except SendFailed as exc:
            raise LabelMakerError(str(exc), sent=exc.sent) from None
        try:
            data = await asyncio.to_thread(parse_json, raw) if raw else None
        except ValueError:
            data = None
        if status == 422 and isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict) and error.get("code") == "invalid_design":
                message = error.get("message")
                raise Rejected(message if isinstance(message, str) else "Design refused.")
        if status in (401, 403):
            raise LabelMakerError(TURNED_DOWN)
        if status >= 500:
            raise LabelMakerError(f"The label maker had a server error (HTTP {status}).")
        if status >= 400:
            raise LabelMakerError(f"The label maker refused the request (HTTP {status}).")
        if data is None:
            raise LabelMakerError("The response did not look like it came from the label maker.")
        return data
