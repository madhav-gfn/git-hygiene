from __future__ import annotations

from typing import Protocol


class LLMProvider(Protocol):
    name: str

    def complete(self, system: str, user: str, max_tokens: int = 500) -> str: ...


class FakeLLM:
    name = "fake"

    def __init__(self, reply: str = "fake reply", raises: Exception | None = None):
        self.reply, self.raises = reply, raises
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, max_tokens: int = 500) -> str:
        self.calls.append((system, user))
        if self.raises:
            raise self.raises
        return self.reply
