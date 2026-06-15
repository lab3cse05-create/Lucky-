"""
app/providers/llm/openai_provider.py
"""
import time
from typing import AsyncIterator
from app.providers.llm.base import BaseLLMProvider, LLMMessage, LLMResponse
from app.core.config import settings


class OpenAIProvider(BaseLLMProvider):
    provider_name = "openai"

    def __init__(self, api_key: str = None, model: str = None):
        self.api_key = api_key or settings.OPENAI_API_KEY
        self.model = model or settings.OPENAI_MODEL
        self._client = None

    def _get_client(self):
        if not self._client:
            from openai import AsyncOpenAI
            self._client = AsyncOpenAI(api_key=self.api_key)
        return self._client

    def _to_openai_messages(self, messages: list[LLMMessage]) -> list[dict]:
        return [{"role": m.role, "content": m.content} for m in messages]

    async def chat(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> LLMResponse:
        client = self._get_client()
        start = time.time()
        try:
            resp = await client.chat.completions.create(
                model=self.model,
                messages=self._to_openai_messages(messages),
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return LLMResponse(
                text=resp.choices[0].message.content.strip(),
                provider=self.provider_name,
                model=self.model,
                prompt_tokens=resp.usage.prompt_tokens,
                completion_tokens=resp.usage.completion_tokens,
                latency_ms=(time.time() - start) * 1000,
            )
        except Exception as e:
            return LLMResponse(text=f"I'm having a brief issue. Could you repeat that?", provider=self.provider_name, model=self.model)

    async def stream(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> AsyncIterator[str]:
        client = self._get_client()
        try:
            stream = await client.chat.completions.create(
                model=self.model,
                messages=self._to_openai_messages(messages),
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
            )
            async for chunk in stream:
                if chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except Exception as e:
            yield "I'm having a brief issue. Could you repeat that?"
