"""
app/services/agent_engine.py
The heart of the system: one AgentSession per call.
Pipeline: Audio → STT → RAG → LLM → TTS → Audio

All providers are resolved from the tenant/agent settings at session start.
No hardcoded providers — fully pluggable.
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class AgentConfig:
    """Resolved config for one agent session."""
    call_id: str
    tenant_id: str
    agent_id: str
    agent_name: str
    first_line: str
    instructions: str
    language: str
    voice: str
    temperature: float
    max_turns: int
    kb_enabled: bool
    transfer_enabled: bool
    transfer_number: Optional[str]
    appointment_booking: bool
    # Provider names
    llm_provider: str
    llm_model: Optional[str]
    tts_provider: str
    tts_voice: Optional[str]
    # Company info
    company_name: str = ""


class AgentSession:
    """
    One instance per active call.
    Holds conversation history, provider references, and session state.
    """

    def __init__(self, config: AgentConfig):
        self.config = config
        self.history: list[dict] = []          # [{role, content}]
        self.turn_count: int = 0
        self.caller_name: str = ""
        self.caller_email: str = ""
        self.caller_phone: str = ""
        self.language: str = config.language   # may update after STT lang detection
        self.started_at: float = time.time()
        self._llm = None
        self._tts = None
        self._stt = None
        self._rag = None

    # ── Provider lazy-loading ─────────────────────────────────

    def _get_llm(self):
        if not self._llm:
            from app.providers.llm.factory import get_llm_provider
            self._llm = get_llm_provider(
                provider_name=self.config.llm_provider,
                model=self.config.llm_model,
            )
        return self._llm

    def _get_tts(self):
        if not self._tts:
            from app.providers.tts.providers import get_tts_provider
            self._tts = get_tts_provider(
                provider_name=self.config.tts_provider,
                voice=self.config.tts_voice,
            )
        return self._tts

    def _get_stt(self):
        if not self._stt:
            from app.providers.stt.providers import get_stt_provider
            self._stt = get_stt_provider()
        return self._stt

    def _get_rag(self):
        if not self._rag:
            from app.services.rag_service import get_rag
            self._rag = get_rag()
        return self._rag

    # ── System prompt ─────────────────────────────────────────

    async def _build_system_prompt(self, user_input: str = "") -> str:
        kb_context = ""
        if self.config.kb_enabled and user_input:
            try:
                rag = self._get_rag()
                kb_context = await rag.search_as_context(
                    query=user_input,
                    tenant_id=self.config.tenant_id,
                    agent_id=self.config.agent_id,
                    max_chars=1500,
                )
            except Exception as e:
                logger.warning(f"KB search failed: {e}")

        llm = self._get_llm()
        return llm.build_system_prompt(
            instructions=self.config.instructions,
            agent_name=self.config.agent_name,
            company_name=self.config.company_name,
            kb_context=kb_context,
            caller_name=self.caller_name,
            language=self.language,
        )

    # ── Core pipeline ─────────────────────────────────────────

    async def process_audio(self, audio_bytes: bytes, sample_rate: int = 16000) -> bytes:
        """
        Full pipeline: audio in → audio out.
        Used when STT is handled here (not by LiveKit).
        """
        # 1. STT
        stt = self._get_stt()
        stt_result = await stt.transcribe(audio_bytes, language=self.language, sample_rate=sample_rate)

        if not stt_result.text.strip():
            return b""

        # Auto-detect language from first turn
        if self.turn_count == 0 and stt_result.language_probability > 0.85:
            if stt_result.language != self.language:
                logger.info(f"Language switched: {self.language} → {stt_result.language}")
                self.language = stt_result.language

        # 2. LLM
        response_text = await self.process_text(stt_result.text)
        if not response_text:
            return b""

        # 3. TTS
        tts = self._get_tts()
        tts_result = await tts.synthesize(response_text, language=self.language, voice=self.config.tts_voice)
        return tts_result.audio

    async def process_text(self, user_input: str) -> str:
        """
        Text in → text out.
        Used when LiveKit handles STT/TTS separately, or for testing.
        """
        if self.turn_count >= self.config.max_turns:
            return "Thank you for calling. Have a great day!"

        if not user_input.strip():
            return ""

        # Extract caller name if mentioned
        self._extract_caller_info(user_input)

        # Build messages
        from app.providers.llm.base import LLMMessage
        system_text = await self._build_system_prompt(user_input)

        messages = [LLMMessage(role="system", content=system_text)]
        for turn in self.history[-20:]:          # last 10 turns (20 messages)
            messages.append(LLMMessage(role=turn["role"], content=turn["content"]))
        messages.append(LLMMessage(role="user", content=user_input))

        # LLM call
        llm = self._get_llm()
        try:
            result = await llm.chat(messages, temperature=self.config.temperature, max_tokens=256)
            response = result.text
        except Exception as e:
            logger.error(f"LLM error: {e}")
            response = "I'm sorry, I had a brief technical issue. Could you say that again?"

        # Update history
        self.history.append({"role": "user", "content": user_input})
        self.history.append({"role": "assistant", "content": response})
        self.turn_count += 1

        # Check for transfer trigger
        if self.config.transfer_enabled and self._should_transfer(response):
            logger.info(f"Transfer triggered → {self.config.transfer_number}")

        logger.debug(f"[{self.config.call_id}] Turn {self.turn_count} | {len(user_input)}→{len(response)} chars")
        return response

    async def stream_response(self, user_input: str):
        """Stream tokens for low-latency TTS pipeline."""
        from app.providers.llm.base import LLMMessage
        system_text = await self._build_system_prompt(user_input)
        messages = [LLMMessage(role="system", content=system_text)]
        for t in self.history[-20:]:
            messages.append(LLMMessage(role=t["role"], content=t["content"]))
        messages.append(LLMMessage(role="user", content=user_input))

        llm = self._get_llm()
        full = ""
        async for token in llm.stream(messages, self.config.temperature, 256):
            full += token
            yield token

        self.history.append({"role": "user", "content": user_input})
        self.history.append({"role": "assistant", "content": full})
        self.turn_count += 1

    # ── Helpers ───────────────────────────────────────────────

    def _extract_caller_info(self, text: str):
        """Extract name/email/phone from conversation."""
        import re
        if not self.caller_name:
            name_patterns = [
                r"(?:my name is|I'm|I am|this is)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)",
                r"(?:name is|called)\s+([A-Z][a-z]+)",
            ]
            for p in name_patterns:
                m = re.search(p, text)
                if m:
                    self.caller_name = m.group(1)
                    break

        if not self.caller_email:
            email_m = re.search(r'[\w.+-]+@[\w-]+\.[a-zA-Z]{2,}', text)
            if email_m:
                self.caller_email = email_m.group(0)

        if not self.caller_phone:
            phone_m = re.search(r'(?:\+?\d[\d\s\-()]{8,14}\d)', text)
            if phone_m:
                self.caller_phone = phone_m.group(0)

    def _should_transfer(self, response: str) -> bool:
        transfer_phrases = [
            "connect you with", "transfer you to", "let me transfer",
            "speak with our team", "connecting you now",
        ]
        return any(p in response.lower() for p in transfer_phrases)

    def get_transcript(self) -> list[dict]:
        return self.history.copy()

    def duration_sec(self) -> int:
        return int(time.time() - self.started_at)

    def session_summary(self) -> dict:
        return {
            "call_id": self.config.call_id,
            "turns": self.turn_count,
            "duration_sec": self.duration_sec(),
            "language_used": self.language,
            "llm_provider": self.config.llm_provider,
            "tts_provider": self.config.tts_provider,
            "caller_name": self.caller_name,
            "caller_email": self.caller_email,
            "caller_phone": self.caller_phone,
        }


# ── Session Registry ──────────────────────────────────────────

class SessionRegistry:
    """In-memory registry of active call sessions. Redis-backed in production."""

    def __init__(self):
        self._sessions: dict[str, AgentSession] = {}

    def create(self, config: AgentConfig) -> AgentSession:
        session = AgentSession(config)
        self._sessions[config.call_id] = session
        logger.info(f"Session created: {config.call_id} | agent={config.agent_name} | llm={config.llm_provider} | tts={config.tts_provider}")
        return session

    def get(self, call_id: str) -> Optional[AgentSession]:
        return self._sessions.get(call_id)

    def remove(self, call_id: str) -> Optional[AgentSession]:
        return self._sessions.pop(call_id, None)

    def active_count(self) -> int:
        return len(self._sessions)


_registry: Optional[SessionRegistry] = None

def get_registry() -> SessionRegistry:
    global _registry
    if not _registry:
        _registry = SessionRegistry()
    return _registry


# ── Factory: build AgentConfig from DB records ────────────────

async def build_agent_config(
    call_id: str,
    agent,          # Agent DB model
    tenant,         # Tenant DB model
) -> AgentConfig:
    """
    Resolve the correct providers for a call session.
    Priority: agent settings → tenant settings → global default.
    """
    tenant_ps = tenant.provider_settings or {}

    def resolve(field, agent_val, tenant_key, default):
        return agent_val or tenant_ps.get(tenant_key) or default

    from app.core.config import settings

    return AgentConfig(
        call_id=call_id,
        tenant_id=str(tenant.id),
        agent_id=str(agent.id),
        agent_name=agent.name,
        company_name=tenant.name,
        first_line=agent.first_line,
        instructions=agent.instructions,
        language=agent.language,
        voice=agent.voice,
        temperature=agent.temperature,
        max_turns=agent.max_turns,
        kb_enabled=agent.kb_enabled,
        transfer_enabled=agent.transfer_enabled,
        transfer_number=agent.transfer_number,
        appointment_booking=agent.appointment_booking,
        llm_provider=resolve("llm_provider", agent.llm_provider, "llm_provider", settings.DEFAULT_LLM_PROVIDER),
        llm_model=resolve("llm_model", agent.llm_model, "llm_model", None),
        tts_provider=resolve("tts_provider", agent.tts_provider, "tts_provider", settings.DEFAULT_TTS_PROVIDER),
        tts_voice=resolve("tts_voice", agent.tts_voice, "tts_voice", None),
    )
