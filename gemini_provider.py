"""
app/providers/llm/gemini_provider.py
"""
import time
from typing import AsyncIterator
from app.providers.llm.base import BaseLLMProvider, LLMMessage, LLMResponse
from app.core.config import settings


class GeminiProvider(BaseLLMProvider):
    provider_name = "gemini"

    def __init__(self, api_key: str = None, model: str = None):
        self.api_key = api_key or settings.GOOGLE_API_KEY
        self.model = model or settings.GEMINI_MODEL
        self._genai = None

    def _get_model(self):
        if not self._genai:
            import google.generativeai as genai
            genai.configure(api_key=self.api_key)
            self._genai = genai.GenerativeModel(
                model_name=self.model,
                generation_config=genai.GenerationConfig(
                    temperature=settings.LLM_TEMPERATURE,
                    max_output_tokens=settings.GEMINI_MAX_TOKENS,
                    top_p=0.9,
                ),
            )
        return self._genai

    def _to_gemini_history(self, messages: list[LLMMessage]):
        """Convert to Gemini chat history format."""
        system_text = ""
        history = []
        for m in messages:
            if m.role == "system":
                system_text = m.content
            elif m.role == "user":
                history.append({"role": "user", "parts": [m.content]})
            elif m.role == "assistant":
                history.append({"role": "model", "parts": [m.content]})
        return system_text, history

    async def chat(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> LLMResponse:
        model = self._get_model()
        system_text, history = self._to_gemini_history(messages)
        start = time.time()
        try:
            chat = model.start_chat(history=history[:-1] if history else [])
            last_msg = history[-1]["parts"][0] if history else ""
            if system_text and not history:
                last_msg = f"[SYSTEM]\n{system_text}\n[/SYSTEM]\n\n{last_msg}"
            resp = await chat.send_message_async(last_msg)
            return LLMResponse(
                text=resp.text.strip(),
                provider=self.provider_name,
                model=self.model,
                latency_ms=(time.time() - start) * 1000,
            )
        except Exception:
            return LLMResponse(text="I'm having a brief issue. Could you repeat that?", provider=self.provider_name, model=self.model)

    async def stream(self, messages: list[LLMMessage], temperature: float = 0.75, max_tokens: int = 512) -> AsyncIterator[str]:
        model = self._get_model()
        system_text, history = self._to_gemini_history(messages)
        try:
            chat = model.start_chat(history=history[:-1] if history else [])
            last_msg = history[-1]["parts"][0] if history else ""
            response = await chat.send_message_async(last_msg, stream=True)
            async for chunk in response:
                if chunk.text:
                    yield chunk.text
        except Exception:
            yield "I'm having a brief issue. Could you repeat that?"
