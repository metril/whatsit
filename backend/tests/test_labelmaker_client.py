import httpx
import pytest
import respx
from fake_labelmaker import LM, PNG, FakeLabelMaker

from whatsit.labelmaker_client import LabelMaker, LabelMakerError, Rejected

DEF = {"type": "text", "tape": {"width_mm": 12, "family": "tze"}, "params": {"lines": ["a"]}}


@pytest.fixture
def lm():
    with respx.mock(assert_all_called=False) as mock:
        yield FakeLabelMaker(mock)


def client(key: str = "lm_test") -> LabelMaker:
    return LabelMaker(LM, key)


async def test_preview_sends_definition_and_key(lm):
    lm.warnings = [{"code": "text_cramped", "severity": "info", "message": "m", "object_id": None}]
    p = await client().preview(DEF)
    assert p.png == PNG
    assert [(w.code, w.severity) for w in p.warnings] == [("text_cramped", "info")]
    assert lm.previews == [{"definition": DEF, "scale": 2}]
    assert lm.requests[-1].headers["authorization"] == "Bearer lm_test"


async def test_types_and_tapes(lm):
    assert await client().types() == {"homebox_asset", "homebox_location", "text"}
    tapes = await client().tapes()
    assert [(t.width_mm, t.family) for t in tapes] == [(12.0, "tze")]


async def test_rejected_is_422_only(lm):
    lm.reject = "too long"
    with pytest.raises(Rejected) as e:
        await client().preview(DEF)
    assert e.value.message == "too long"
    for status, body in [
        (422, {"error": {"code": "validation_error", "message": "x"}}),
        (400, {}),
        (500, {}),
        (401, {}),
    ]:
        lm.forced = httpx.Response(status, json=body)
        with pytest.raises(LabelMakerError):
            await client().preview(DEF)
    lm.forced = httpx.Response(200, content=b"<html>")
    with pytest.raises(LabelMakerError):
        await client().preview(DEF)
    lm.forced = httpx.ConnectError("down")
    with pytest.raises(LabelMakerError):
        await client().types()


async def test_errors_never_hold_the_key(lm):
    key = "lm_secretvalue"
    lm.forced = httpx.Response(401, json={"error": {"message": key}})
    with pytest.raises(LabelMakerError) as e:
        await client(key).tapes()
    assert key not in str(e.value)
    lm.forced = httpx.ConnectError(f"boom {key}")
    with pytest.raises(LabelMakerError) as e:
        await client(key).tapes()
    assert key not in str(e.value) and key not in repr(e.value)


async def test_print_returns_job_id(lm):
    assert await client().print([DEF, DEF]) == "job-1"
    assert lm.prints == [{"labels": [DEF, DEF]}]
    with pytest.raises(ValueError):
        await client().print([])
    with pytest.raises(ValueError):
        await client().print([DEF] * 101)
    lm.states = ["queued", "done"]
    assert await client().job("job-1") == "queued"
    assert await client().job("job-1") == "done"
    lm.states = ["weird"]
    with pytest.raises(LabelMakerError):
        await client().job("job-1")
