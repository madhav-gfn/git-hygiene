"""openrouter / openai / anthropic / ollama via httpx (lazy-imported)."""
from __future__ import annotations

import os

DEFAULT_MODELS = {
    "openrouter": "openrouter/free",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-haiku-5-5",
    "ollama": "llama3.1",
}


class OpenRouterLLMProvider:
    name = "openrouter"

    def __init__(self, model: str | None = None, timeout: float = 30.0, api_key: str | None = None):
        self.model = model or os.environ.get("HYGIENE_AI_MODEL") or DEFAULT_MODELS["openrouter"]
        self.timeout = timeout
        self.api_key = api_key if api_key is not None else os.environ.get("OPENROUTER_API_KEY", "")

    def complete(self, system: str, user: str, max_tokens: int = 500) -> str:
        import httpx

        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY not set")
        r = httpx.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"].get("content") or ""
        return content.strip()


class OpenAIProvider:
    name = "openai"

    def __init__(self, model: str | None = None, timeout: float = 30.0):
        self.model = model or os.environ.get("HYGIENE_AI_MODEL") or DEFAULT_MODELS["openai"]
        self.timeout = timeout

    def complete(self, system: str, user: str, max_tokens: int = 500) -> str:
        import httpx

        r = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={
                "model": self.model,
                "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"].get("content") or ""
        return content.strip()


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str | None = None, timeout: float = 30.0):
        self.model = model or os.environ.get("HYGIENE_AI_MODEL") or DEFAULT_MODELS["anthropic"]
        self.timeout = timeout

    def complete(self, system: str, user: str, max_tokens: int = 500) -> str:
        import httpx

        r = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
            json={
                "model": self.model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json()["content"]).strip()


class OllamaProvider:
    name = "ollama"

    def __init__(self, model: str | None = None, timeout: float = 120.0):
        self.model = model or os.environ.get("HYGIENE_AI_MODEL") or DEFAULT_MODELS["ollama"]
        self.timeout = timeout
        self.host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")

    def complete(self, system: str, user: str, max_tokens: int = 500) -> str:
        import httpx

        r = httpx.post(
            f"{self.host}/api/chat",
            json={
                "model": self.model,
                "stream": False,
                "options": {"num_predict": max_tokens},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        content = r.json()["message"].get("content") or ""
        return content.strip()


def get_provider(name: str, model: str | None = None):
    return {
        "openrouter": OpenRouterLLMProvider,
        "openai": OpenAIProvider,
        "anthropic": AnthropicProvider,
        "ollama": OllamaProvider,
    }[name](model)


def resolve_ai_provider(ai_provider: str | None = None, ai_model: str | None = None):
    """Resolve LLM provider: explicit flag > HYGIENE_AI_PROVIDER > OpenRouter (if key) > None."""
    if ai_provider == "none":
        return None
    name = ai_provider or os.environ.get("HYGIENE_AI_PROVIDER")
    if name == "none":
        return None
    if not name and os.environ.get("OPENROUTER_API_KEY"):
        name = "openrouter"
    if not name:
        return None
    return get_provider(name, ai_model)
