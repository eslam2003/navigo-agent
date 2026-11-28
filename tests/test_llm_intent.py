from datetime import date

import httpx
import pytest

from app.agent.intent import heuristic_parse, parse_intent
from app.agent.llm import LLMError
from app.agent.llm.gemini import GeminiProvider
from app.core.ratelimit import AsyncRateLimiter, RetryableError, with_retry


async def no_sleep(_):
    return None


# ------------------------------------------------------------------ retry / rate limit


async def test_retry_then_success():
    calls = {"n": 0}

    async def fn():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RetryableError("503")
        return "ok"

    assert await with_retry(fn, max_retries=5, sleep=no_sleep) == "ok"
    assert calls["n"] == 3


async def test_retry_gives_up():
    async def fn():
        raise RetryableError("429")

    with pytest.raises(RetryableError):
        await with_retry(fn, max_retries=2, sleep=no_sleep)


async def test_retry_honours_retry_after():
    waits = []

    async def rec(d):
        waits.append(d)

    async def fn():
        if not waits:
            raise RetryableError("429", retry_after=17)
        return 1

    await with_retry(fn, max_retries=3, sleep=rec)
    assert waits[0] >= 17


# ------------------------------------------------------------------ gemini provider


def gemini_with(handler) -> GeminiProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GeminiProvider("k", "m", limiter=AsyncRateLimiter(), max_retries=2, client=client)


def ok_body(text: str) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


async def test_gemini_retries_on_503(monkeypatch):
    monkeypatch.setattr("app.core.ratelimit.backoff_delay", lambda *a: 0)
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        assert req.headers["x-goog-api-key"] == "k"
        if len(seen) == 1:
            return httpx.Response(503, json={"error": {"code": 503}})
        return httpx.Response(200, json=ok_body('{"action": "book"}'))

    assert await gemini_with(handler).generate_json("s", "p") == {"action": "book"}
    assert len(seen) == 2


async def test_gemini_falls_back_to_next_model(monkeypatch):
    monkeypatch.setattr("app.core.ratelimit.backoff_delay", lambda *a: 0)

    def handler(req: httpx.Request):
        if "/models/primary:" in req.url.path:
            return httpx.Response(503, json={})
        return httpx.Response(200, json=ok_body('{"action": "help"}'))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    g = GeminiProvider(
        "k", "primary", fallback_models=["lite"], limiter=AsyncRateLimiter(), client=client
    )
    assert await g.generate_json("s", "p") == {"action": "help"}
    # breaker: second call goes straight to the fallback
    calls_before = len(seen := [])

    def handler2(req):
        seen.append(req.url.path)
        return handler(req)

    g._client = httpx.AsyncClient(transport=httpx.MockTransport(handler2))
    await g.generate_json("s", "p")
    assert calls_before == 0 and all("/models/lite:" in p for p in seen)


async def test_gemini_non_retryable_error():
    def handler(req):
        return httpx.Response(400, json={"error": "bad"})

    with pytest.raises(LLMError):
        await gemini_with(handler).generate_json("s", "p")


# ------------------------------------------------------------------ intent


class FakeLLM:
    name = "fake"

    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.calls = result, exc, 0

    async def generate_json(self, system, prompt):
        self.calls += 1
        assert "passport" in system  # catalog is passed in the prompt
        if self.exc:
            raise self.exc
        return self.result


async def test_parse_intent_llm_path():
    llm = FakeLLM(
        {
            "action": "book",
            "service": "passport",
            "earliest": "2026-12-01",
            "monitor_if_none": True,
            "language": "ar",
        }
    )
    intent, src = await parse_intent("احجزلي جواز", llm, today=date(2026, 11, 28))
    assert src == "llm" and llm.calls == 1
    assert intent.service == "passport" and intent.monitor_if_none
    assert intent.earliest == date(2026, 12, 1)


async def test_unknown_service_code_is_dropped_and_clarified():
    intent, _ = await parse_intent("x", FakeLLM({"action": "book", "service": "nusuk"}))
    assert intent.service is None and intent.clarification


async def test_falls_back_to_heuristic_when_llm_down():
    intent, src = await parse_intent(
        "احجزلي أقرب ميعاد جواز سفر ولو مفيش راقب وبلغني", FakeLLM(exc=LLMError("503"))
    )
    assert src == "heuristic"
    assert intent.action == "book" and intent.service == "passport" and intent.monitor_if_none
    assert intent.language == "ar"


@pytest.mark.parametrize(
    ("text", "action", "service"),
    [
        ("book a dental check-up", "book", "dental"),
        ("watch visa slots and notify me", "monitor", "visa"),
        ("what is my status", "status", None),
        ("hello there", "unknown", None),
    ],
)
def test_heuristic(text, action, service):
    i = heuristic_parse(text)
    assert (i.action, i.service) == (action, service)


@pytest.mark.live
async def test_live_gemini_intent():
    from app.agent.llm import get_llm

    intent, src = await parse_intent(
        "Book me the nearest passport renewal slot next week; if none, monitor and notify me",
        get_llm(),
    )
    assert src == "llm", "Gemini did not answer (likely 503/429)"
    assert intent.action == "book" and intent.service == "passport" and intent.monitor_if_none
