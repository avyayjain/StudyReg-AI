"""Deterministic offline mock LLM client for unit and integration testing."""

from __future__ import annotations

from studyreg.providers.exceptions import ProviderExecutionError, ProviderTimeoutError
from studyreg.providers.schemas import LLMGenerationRequest, LLMGenerationResponse, TokenUsage


class MockLLMClient:
    """Test-only LLM client returning predictable typed responses with zero network."""

    def __init__(
        self,
        *,
        model_id: str = "mock-llm-v1",
        canned_response: str | None = None,
        simulate_timeout: bool = False,
        simulate_error: bool = False,
    ) -> None:
        if not model_id.strip():
            raise ValueError("model_id must not be empty.")
        self._provider_id = "mock"
        self._model_id = model_id.strip()
        self._canned_response = canned_response
        self._simulate_timeout = simulate_timeout
        self._simulate_error = simulate_error

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def model_id(self) -> str:
        return self._model_id

    def generate(self, request: LLMGenerationRequest) -> LLMGenerationResponse:
        if self._simulate_timeout:
            raise ProviderTimeoutError(
                f"Mock LLM request exceeded {request.timeout_seconds}s timeout.",
                provider=self._provider_id,
            )
        if self._simulate_error:
            raise ProviderExecutionError(
                "Simulated mock LLM execution failure.",
                provider=self._provider_id,
            )

        last_user_msg = next(
            (m.content for m in reversed(request.messages) if m.role == "user"),
            request.messages[-1].content,
        )
        text = (
            self._canned_response
            if self._canned_response is not None
            else f"[MOCK:{self._model_id}] {last_user_msg}"
        )
        prompt_tokens = sum(max(1, len(m.content.split())) for m in request.messages)
        if request.system_prompt:
            prompt_tokens += max(1, len(request.system_prompt.split()))
        prompt_tokens += sum(max(1, len(c.split())) for c in request.context_chunks)
        completion_tokens = max(1, len(text.split()))

        return LLMGenerationResponse(
            text=text,
            provider_id=self._provider_id,
            model_id=self._model_id,
            finish_reason="mock",
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
        )
