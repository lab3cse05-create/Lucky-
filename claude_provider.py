"""
app/providers/llm/claude_provider.py
"""
import time
from typing import AsyncIterator
from app.providers.llm.base import BaseLLMProvider, LLMMessage, LLMResponse
from app.core.config import settings


class ClaudeProvider(BaseLLMProvider):
    provider_name = "claude"

    def __init__(self, api_key: str = None, model: str = None):
        self.api_key = api_key or settings.ANTHROPIC_API_KEY
        self.model = model or settings.CLAUDE_MODEL
        self._client = None

    def _get_client(self):
        if not self._client:
            import anthropic
            self._client = anthropic.AsyncAnthropic(api_key=self.api_key)
        return self._client

    def _split_messages(self, messages: list[LLMMessage]) -> tuple[str, list[dict]]:
        """Claude requires system separate from conversation messages."""
        system = ""
        conv = []
        for m in messages:
            if m.role == "system":
                system = m.content
            else:
                role = "assistant" if m.role == "assistant" else "user"
                conv.append({"role": role, "content": m.content})
        return system, conv

    async def chat(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> LLMResponse:
        client = self._get_client()
        system, conv = self._split_messages(messages)
        start = time.time()
        try:
            resp = await client.messages.create(
                model=self.model,
                system=system,
                messages=conv,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return LLMResponse(
                text=resp.content[0].text.strip(),
                provider=self.provider_name,
                model=self.model,
                prompt_tokens=resp.usage.input_tokens,
                completion_tokens=resp.usage.output_tokens,
                latency_ms=(time.time() - start) * 1000,
            )
        except Exception:
            return LLMResponse(text="I'm having a brief issue. Could you repeat that?", provider=self.provider_name, model=self.model)

    async def stream(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> AsyncIterator[str]:
        client = self._get_client()
        system, conv = self._split_messages(messages)
        try:
            async with client.messages.stream(
                model=self.model, system=system, messages=conv,
                temperature=temperature, max_tokens=max_tokens,
            ) as s:
                async for text in s.text_stream:
                    yield text
        except Exception:
            yield "I'm having a brief issue. Could you repeat that?"
