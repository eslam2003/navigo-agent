"""Gemini provider over the REST API (no SDK, so retries stay under our control)."""

import json
import logging
import time

import httpx

from app.agent.llm.base import LLMError
from app.core.ratelimit import AsyncRateLimiter, RetryableError, with_retry

log = logging.getLogger(__name__)
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _retry_after(resp: httpx.Response) -> float | None:
    h = resp.headers.get("retry-after")
    if h and h.replace(".", "", 1).isdigit():
        return float(h)
    # Gemini puts a RetryInfo detail in the body for 429s, e.g. "retryDelay": "17s"
    try:
        for d in resp.json().get("error", {}).get("details", []):
            delay = d.get("retryDelay")
            if delay and delay.endswith("s"):
                return float(delay[:-1])
    except (ValueError, AttributeError):
        pass
    return None


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        limiter: AsyncRateLimiter,
        fallback_models: list[str] | None = None,
        max_retries: int = 2,
        timeout: float = 45.0,
        client: httpx.AsyncClient | None = None,
    ):
        self._key = api_key
        self.model = model
        self.models = [model, *[m for m in (fallback_models or []) if m != model]]
        self._limiter = limiter
        self._max_retries = max_retries
        self._down_until: dict[str, float] = {}
        self._client = client or httpx.AsyncClient(timeout=timeout)

    BREAKER_SECONDS = 600.0

    async def generate_json(self, system: str, prompt: str) -> dict:
        last: Exception | None = None
        now = time.monotonic()
        # Circuit breaker: skip models that failed recently, unless all of them did.
        healthy = [m for m in self.models if self._down_until.get(m, 0) <= now] or self.models
        for model in healthy:
            try:
                result = await self._generate_json(model, system, prompt)
                self._down_until.pop(model, None)
                return result
            except LLMError as e:
                if not getattr(e, "transient", False):
                    raise
                self._down_until[model] = time.monotonic() + self.BREAKER_SECONDS
                log.warning("model %s unavailable, trying next fallback", model)
                last = e
        raise LLMError(f"All Gemini models unavailable: {last}")

    async def _generate_json(self, model: str, system: str, prompt: str) -> dict:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        }

        async def call() -> dict:
            try:
                resp = await self._client.post(
                    f"{BASE_URL}/models/{model}:generateContent",
                    headers={"x-goog-api-key": self._key},
                    json=body,
                )
            except (httpx.TimeoutException, httpx.TransportError) as e:
                raise RetryableError(type(e).__name__) from e
            if resp.status_code in RETRYABLE_STATUS:
                raise RetryableError(f"HTTP {resp.status_code}", _retry_after(resp))
            if resp.status_code != 200:
                # Never include request headers in errors (API key).
                raise LLMError(f"Gemini HTTP {resp.status_code}: {resp.text[:200]}")
            return resp.json()

        try:
            data = await with_retry(call, max_retries=self._max_retries, limiter=self._limiter)
        except RetryableError as e:
            err = LLMError(f"{model} unavailable after retries: {e}")
            err.transient = True  # type: ignore[attr-defined]
            raise err from e

        try:
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            return json.loads(text)
        except (KeyError, IndexError, json.JSONDecodeError) as e:
            raise LLMError(f"Unparseable Gemini output: {e}") from e

    async def aclose(self) -> None:
        await self._client.aclose()
