"""Shared OpenAI-compatible client configuration for AI operations."""

from functools import lru_cache

from django.conf import settings
from openai import OpenAI


@lru_cache(maxsize=4)
def _client_for(api_key, base_url):
    options = {"api_key": api_key}
    if base_url:
        options["base_url"] = base_url
    return OpenAI(**options)


def get_ai_client_and_model(*, provider_override=None, vision=False):
    """Return the configured provider client and text or vision model."""
    provider = str(
        provider_override or getattr(settings, "AI_PROVIDER", "openai")
    ).strip().lower()

    if provider == "groq":
        api_key = getattr(settings, "GROQ_API_KEY", "")
        model = (
            getattr(settings, "GROQ_VISION_MODEL", "qwen/qwen3.8-27b")
            if vision
            else getattr(settings, "GROQ_MODEL", "openai/gpt-oss-120b")
        )
        base_url = getattr(
            settings,
            "GROQ_BASE_URL",
            "https://api.groq.com/openai/v1",
        )
    elif provider == "openai":
        api_key = getattr(settings, "OPENAI_API_KEY", "")
        model = getattr(settings, "OPENAI_MODEL", "gpt-4.1")
        base_url = None
    else:
        raise ValueError("AI_PROVIDER must be either 'openai' or 'groq'.")

    if not api_key:
        return None, model

    return _client_for(api_key, base_url), model
