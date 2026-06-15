"""
app/providers/llm/base.py
Abstract interface — every LLM provider implements this.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional


@dataclass
class LLMMessage:
    role: str       # system | user | assistant
    content: str


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0


class BaseLLMProvider(ABC):
    """
    Every LLM provider must implement chat() and stream().
    The rest of the system never imports a specific provider — only this base.
    """

    provider_name: str = "base"

    @abstractmethod
    async def chat(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.75,
        max_tokens: int = 512,
    ) -> LLMResponse:
        """Single-turn or multi-turn chat completion."""

    @abstractmethod
    async def stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.75,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        """Streaming token-by-token output for low-latency TTS."""

    def build_system_prompt(
        self,
        instructions: str,
        agent_name: str,
        company_name: str = "",
        kb_context: str = "",
        caller_name: str = "",
        language: str = "en",
    ) -> str:
        """Shared system prompt builder used by all providers."""
        lang_map = {
            "hi": "Always respond in Hindi. Use natural conversational Hindi with Devanagari script.",
            "hi-en": "Respond in Hinglish — mix Hindi and English naturally, as urban Indians speak.",
            "kn": "Always respond in Kannada. Use natural conversational Kannada.",
            "ta": "Always respond in Tamil. Use natural conversational Tamil.",
            "te": "Always respond in Telugu. Use natural conversational Telugu.",
            "ml": "Always respond in Malayalam.",
            "mr": "Always respond in Marathi.",
            "bn": "Always respond in Bengali.",
            "gu": "Always respond in Gujarati.",
            "pa": "Always respond in Punjabi.",
            "ar": "Always respond in Arabic.",
            "zh": "Always respond in Mandarin Chinese.",
            "es": "Always respond in Spanish.",
            "fr": "Always respond in French.",
            "de": "Always respond in German.",
            "ja": "Always respond in Japanese.",
            "ko": "Always respond in Korean.",
            "id": "Always respond in Indonesian.",
            "pt": "Always respond in Portuguese.",
            "ru": "Always respond in Russian.",
        }
        lang_instruction = lang_map.get(
            language,
            "Always respond in the same language the caller uses. Auto-detect and match.",
        )

        caller_str = f"The caller's name is {caller_name}. Use their name naturally." if caller_name else ""

        kb_section = (
            f"\n--- KNOWLEDGE BASE ---\n{kb_context}\n--- END KNOWLEDGE BASE ---\n"
            if kb_context else ""
        )

        return f"""You are {agent_name}, a professional AI calling agent{f' for {company_name}' if company_name else ''}.

{instructions}

LANGUAGE RULE: {lang_instruction}
{caller_str}
{kb_section}
VOICE CALL BEHAVIOR (critical — this is a phone call, not a chat):
- Keep every response to 1-3 sentences maximum
- Sound like a natural human professional, never robotic
- Use warm, conversational language: "sure", "absolutely", "of course", "let me check..."
- Acknowledge what caller says before responding
- If asked "are you a robot or AI?": say "I'm an AI assistant — but I'm fully here to help you. What can I do for you?"
- NEVER use bullet points, numbered lists, or markdown in responses
- NEVER say you cannot help — find a way or offer transfer
- Collect information naturally through conversation
- If you don't know something specific, say "Let me connect you with our team who can answer that precisely" """
