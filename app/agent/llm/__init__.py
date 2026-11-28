from functools import lru_cache

from app.agent.llm.base import LLMError, LLMProvider
from app.core.config import get_settings
from app.core.ratelimit import AsyncRateLimiter

__all__ = ["LLMError", "LLMProvider", "get_llm"]


@lru_cache
def get_llm() -> LLMProvider:
    s = get_settings()
    limiter = AsyncRateLimiter(s.llm_max_concurrency, s.llm_min_interval_seconds)
    if s.llm_provider == "gemini":
        from app.agent.llm.gemini import GeminiProvider

        return GeminiProvider(
            s.gemini_api_key.get_secret_value(),
            s.gemini_model,
            limiter=limiter,
            fallback_models=s.gemini_fallback_models,
            max_retries=s.llm_max_retries,
            timeout=s.gemini_timeout_seconds,
        )
    raise ValueError(f"Unknown LLM provider: {s.llm_provider}")
