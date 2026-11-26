"""Builds the model, web and source for the current settings (one place, so the sandbox rules cannot be bypassed)."""
from __future__ import annotations

from .config import Settings
from .demo_llm import DemoLLM
from .llm import LLM, AnthropicLLM
from .sources import LeadSource, make_source
from .web import Web, make_web


def make_llm(settings: Settings) -> LLM | None:
    if settings.demo_mode:
        return DemoLLM()
    if settings.anthropic_key or (settings.llm_mode == "replay" and settings.cassette):
        return AnthropicLLM(settings)
    return None


def runtime(settings: Settings) -> tuple[LLM | None, Web, LeadSource]:
    return make_llm(settings), make_web(settings), make_source(settings)
