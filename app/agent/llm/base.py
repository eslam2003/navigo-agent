"""Provider-agnostic LLM interface. The LLM only parses intent and plans; it never acts."""

from typing import Protocol


class LLMError(Exception):
    """LLM unavailable or returned unusable output after retries."""


class LLMProvider(Protocol):
    name: str

    async def generate_json(self, system: str, prompt: str) -> dict:
        """Return a JSON object produced by the model for the given prompt."""
        ...
