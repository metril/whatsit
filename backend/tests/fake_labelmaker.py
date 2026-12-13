"""A small label maker for tests: records requests, scripted 422s, warnings and job states."""

import base64

import httpx
import respx

LM = "https://labels.example.com"
BASE = f"{LM}/api/v1"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class FakeLabelMaker:
    def __init__(self, mock: respx.MockRouter, key: str = "lm_test") -> None:
        self.key = key
        self.types = ["homebox_asset", "homebox_location", "text"]
        self.tape_list = [{"nominal_mm": 12, "family": "tze", "print_dots": 70}]
        self.requests: list[httpx.Request] = []
        self.previews: list[dict] = []
        self.prints: list[dict] = []
        self.reject: str | None = None  # a 422 invalid_design with this message
        self.warnings: list[dict] = []
        self.states: list[str] = ["queued", "printing", "done"]  # one per job poll, last repeats
        self.forced: httpx.Response | Exception | None = None  # answers everything
        mock.route(host="labels.example.com").mock(side_effect=self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        import json

        self.requests.append(request)
        if self.forced is not None:
            if isinstance(self.forced, Exception):
                raise self.forced
            return self.forced
        if request.headers.get("authorization") != f"Bearer {self.key}":
            return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "no"}})
        path = request.url.path.removeprefix("/api/v1")
        if request.method == "GET" and path == "/label-types":
            return httpx.Response(200, json=[{"type": t} for t in self.types])
        if request.method == "GET" and path == "/tapes":
            return httpx.Response(200, json=self.tape_list)
        if request.method == "POST" and path == "/render/preview":
            body = json.loads(request.content)
            self.previews.append(body)
            if self.reject:
                return self._invalid()
            return httpx.Response(
                200,
                json={
                    "png_b64": base64.b64encode(PNG).decode(),
                    "png_width_px": 1,
                    "png_height_px": 1,
                    "length_mm": 40.0,
                    "min_feed_mm": 0.0,
                    "warnings": self.warnings,
                },
            )
        if request.method == "POST" and path == "/print":
            body = json.loads(request.content)
            self.prints.append(body)
            if self.reject:
                return self._invalid()
            return httpx.Response(202, json={"job_id": f"job-{len(self.prints)}"})
        if request.method == "GET" and path.startswith("/print/jobs/"):
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return httpx.Response(200, json={"status": state, "error": None})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})

    def _invalid(self) -> httpx.Response:
        return httpx.Response(
            422, json={"error": {"code": "invalid_design", "message": self.reject}}
        )
