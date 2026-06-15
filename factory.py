"""
app/providers/llm/factory.py
Resolves provider name → singleton instance.
Tenant settings override global defaults.
"""
from functools import lru_cache
from typing import Optional
from app.providers.llm.base import BaseLLMProvider
from app.core.config import settings

_instances: dict[str, BaseLLMProvider] = {}

def get_llm_provider(
    provider_name: str = None,
    api_key: str = None,
    model: str = None,
) -> BaseLLMProvider:
    """
    Returns provider instance.
    provider_name: openai | claude | gemini | qwen
    api_key / model: optional per-tenant overrides.
    """
    name = (provider_name or settings.DEFAULT_LLM_PROVIDER).lower()
    cache_key = f"{name}:{api_key or ''}:{model or ''}"

    if cache_key not in _instances:
        if name == "openai":
            from app.providers.llm.openai_provider import OpenAIProvider
            _instances[cache_key] = OpenAIProvider(api_key=api_key, model=model)
        elif name == "claude":
            from app.providers.llm.claude_provider import ClaudeProvider
            _instances[cache_key] = ClaudeProvider(api_key=api_key, model=model)
        elif name == "gemini":
            from app.providers.llm.gemini_provider import GeminiProvider
            _instances[cache_key] = GeminiProvider(api_key=api_key, model=model)
        elif name == "qwen":
            from app.providers.llm.qwen_provider import QwenProvider
            _instances[cache_key] = QwenProvider(model=model)
        else:
            raise ValueError(
                f"Unknown LLM provider: '{name}'. "
                f"Valid: openai | claude | gemini | qwen"
            )

    return _instances[cache_key]


def get_provider_for_tenant(tenant_settings: dict) -> BaseLLMProvider:
    """
    Load the correct LLM provider for a tenant based on their settings.
    tenant_settings example:
      {"llm_provider": "openai", "llm_api_key": "sk-...", "llm_model": "gpt-4o"}
    """
    return get_llm_provider(
        provider_name=tenant_settings.get("llm_provider"),
        api_key=tenant_settings.get("llm_api_key"),
        model=tenant_settings.get("llm_model"),
    )

LLM_PROVIDER_OPTIONS = {
    "openai":  {"name": "OpenAI GPT",      "models": ["gpt-4o", "gpt-4o-mini", "gpt-4-turbo"], "cost": "high"},
    "claude":  {"name": "Anthropic Claude", "models": ["claude-sonnet-4-6", "claude-haiku-4-5-20251001"], "cost": "high"},
    "gemini":  {"name": "Google Gemini",   "models": ["gemini-2.0-flash-001", "gemini-1.5-pro"], "cost": "medium"},
    "qwen":    {"name": "Qwen (Self-hosted)", "models": ["qwen2.5:7b", "qwen2.5:14b", "qwen2.5:32b"], "cost": "free"},
}
