"""
app/providers/llm/qwen_provider.py
Qwen via Ollama (self-hosted) or any OpenAI-compatible endpoint.
Zero cost — runs on your own hardware.

Setup:
  curl -fsSL https://ollama.ai/install.sh | sh
  ollama pull qwen2.5:7b    # 4.7GB, good quality
  ollama pull qwen2.5:14b   # 9GB,  better quality
  ollama serve              # starts on localhost:11434
"""
import time
from typing import AsyncIterator
from app.providers.llm.base import BaseLLMProvider, LLMMessage, LLMResponse
from app.core.config import settings


class QwenProvider(BaseLLMProvider):
    provider_name = "qwen"

    def __init__(self, base_url: str = None, model: str = None, api_key: str = None):
        self.base_url = base_url or settings.QWEN_BASE_URL
        self.model = model or settings.QWEN_MODEL
        self.api_key = api_key or settings.QWEN_API_KEY
        self._client = None

    def _get_client(self):
        if not self._client:
            from openai import AsyncOpenAI
            # Ollama exposes an OpenAI-compatible API
            self._client = AsyncOpenAI(
                base_url=self.base_url,
                api_key=self.api_key,
            )
        return self._client

    def _to_messages(self, messages: list[LLMMessage]) -> list[dict]:
        return [{"role": m.role, "content": m.content} for m in messages]

    async def chat(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> LLMResponse:
        client = self._get_client()
        start = time.time()
        try:
            resp = await client.chat.completions.create(
                model=self.model,
                messages=self._to_messages(messages),
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return LLMResponse(
                text=resp.choices[0].message.content.strip(),
                provider=self.provider_name,
                model=self.model,
                prompt_tokens=getattr(resp.usage, "prompt_tokens", 0),
                completion_tokens=getattr(resp.usage, "completion_tokens", 0),
                latency_ms=(time.time() - start) * 1000,
            )
        except Exception as e:
            return LLMResponse(
                text="I'm having a brief issue. Could you repeat that?",
                provider=self.provider_name,
                model=self.model,
            )

    async def stream(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> AsyncIterator[str]:
        client = self._get_client()
        try:
            stream = await client.chat.completions.create(
                model=self.model,
                messages=self._to_messages(messages),
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
            )
            async for chunk in stream:
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except Exception:
            yield "I'm having a brief issue. Could you repeat that?"

    @staticmethod
    async def check_available_models(base_url: str = None) -> list[str]:
        """List models available in Ollama."""
        import httpx
        url = (base_url or settings.QWEN_BASE_URL).replace("/v1", "")
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(f"{url}/api/tags", timeout=5)
                data = resp.json()
                return [m["name"] for m in data.get("models", [])]
        except Exception:
            return []
