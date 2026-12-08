"""LLM providers: a scripted offline mock plus OpenAI, Anthropic, Gemini/Vertex and Mistral."""

from __future__ import annotations

from smb_agent.agent.llm.base import LLM
from smb_agent.config import Settings

PROVIDERS = ("mock", "mock-injectable", "openai", "anthropic", "gemini", "vertex", "mistral")


def make_llm(settings: Settings, provider: str | None = None) -> LLM:
    name = (provider or settings.llm_provider).lower()
    if name in ("mock", "mock-injectable"):
        from smb_agent.agent.llm.mock import MockLLM

        return MockLLM(injectable=name == "mock-injectable", tz=settings.timezone)
    from smb_agent.agent.llm.providers import make_provider

    llm: LLM = make_provider(
        name,
        settings.llm_model,
        settings.llm_api_key.get_secret_value(),
        project=settings.gcp_project,
        location=settings.gcp_location,
        temperature=settings.llm_temperature,
    )
    return llm


__all__ = ["LLM", "PROVIDERS", "make_llm"]
