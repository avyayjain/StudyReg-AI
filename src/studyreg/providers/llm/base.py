"""Provider-independent contract for language model text generation."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from studyreg.providers.schemas import LLMGenerationRequest, LLMGenerationResponse


@runtime_checkable
class LLMClient(Protocol):
    """Contract for local or EU-hosted LLM clients."""

    @property
    def provider_id(self) -> str:
        """Stable identifier of the backend provider (e.g., 'mock', 'local', 'eu_api')."""
        ...

    @property
    def model_id(self) -> str:
        """Stable model name and/or quantization revision."""
        ...

    def generate(self, request: LLMGenerationRequest) -> LLMGenerationResponse:
        """Execute a synchronous text generation request and return typed output."""
        ...
