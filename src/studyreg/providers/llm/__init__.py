"""LLM client interfaces and test implementations."""

from __future__ import annotations

from studyreg.providers.llm.base import LLMClient
from studyreg.providers.llm.local import LlamaCppLLMClient
from studyreg.providers.llm.mock import MockLLMClient

__all__ = [
    "LLMClient",
    "LlamaCppLLMClient",
    "MockLLMClient",
]
