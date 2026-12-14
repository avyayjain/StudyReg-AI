"""Explicit outbound provider-boundary protection for LLM generation requests."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from studyreg.providers.exceptions import ProviderConfigurationError, ProviderExecutionError
from studyreg.providers.schemas import LLMGenerationRequest, LLMMessage
from studyreg.security.pii import CustomPIIPattern, scrub_pii

INTERNAL_ONLY_PROVIDERS = frozenset({"mock", "local"})


class OutboundLLMRequest(BaseModel):
    """Explicitly prepared, PII-scrubbed LLM request destined for an external provider.

    Separates outbound payloads from internal `LLMGenerationRequest` instances so
    original student questions, system/developer prompts, and retrieved official
    regulation `context_chunks` remain unmutated inside the application.
    """

    model_config = ConfigDict(frozen=True)

    request: LLMGenerationRequest
    target_provider: str = Field(min_length=1)
    scrubbed_user_message_count: int = Field(ge=0)
    boundary_applied: Literal[True] = True


def prepare_outbound_llm_request(
    request: LLMGenerationRequest,
    *,
    target_provider: str = "eu_api",
    custom_patterns: Sequence[CustomPIIPattern] | None = None,
) -> OutboundLLMRequest:
    """Return a validated, PII-scrubbed outbound copy for an external LLM provider.

    Preserves:
    - The original `request` and `LLMMessage` objects without mutation.
    - `system_prompt`, `context_chunks` (official regulation evidence), and all
      non-`user` message roles (such as `system`, `assistant`, or future
      `developer` roles) verbatim.
    - Message ordering and generation parameters (`temperature`, `max_tokens`,
      `timeout_seconds`, `stop_sequences`).

    Note: External LLM transmission clients are not wired in Phase 0; this helper
    establishes the explicit boundary transform for future external adapters.
    """
    if not isinstance(target_provider, str):
        raise ProviderConfigurationError(
            "target_provider must be a string.",
            error_code="INVALID_TARGET_PROVIDER",
        )
    normalized_provider = target_provider.strip().lower()
    if not normalized_provider:
        raise ProviderConfigurationError(
            "target_provider must not be empty.",
            provider=None,
            error_code="INVALID_TARGET_PROVIDER",
        )
    if normalized_provider in INTERNAL_ONLY_PROVIDERS:
        raise ProviderConfigurationError(
            f"Outbound PII boundary is for external providers, got '{normalized_provider}'.",
            provider=normalized_provider,
            error_code="INVALID_EXTERNAL_BOUNDARY_TARGET",
        )

    outbound_messages: list[LLMMessage] = []
    scrubbed_user_count = 0

    for msg in request.messages:
        if msg.role == "user":
            try:
                scrubbed_content = scrub_pii(msg.content, custom_patterns=custom_patterns)
            except Exception:
                raise ProviderExecutionError(
                    "Failed to scrub outbound user message before external provider handoff.",
                    provider=normalized_provider,
                    error_code="OUTBOUND_SCRUB_ERROR",
                ) from None
            if scrubbed_content is None or not scrubbed_content.strip():
                raise ProviderExecutionError(
                    "Outbound user message was empty after PII scrubbing.",
                    provider=normalized_provider,
                    error_code="OUTBOUND_SCRUB_ERROR",
                )
            outbound_messages.append(LLMMessage(role=msg.role, content=scrubbed_content))
            scrubbed_user_count += 1
        else:
            outbound_messages.append(LLMMessage(role=msg.role, content=msg.content))

    outbound_request = LLMGenerationRequest(
        system_prompt=request.system_prompt,
        messages=outbound_messages,
        context_chunks=list(request.context_chunks),
        temperature=request.temperature,
        max_tokens=request.max_tokens,
        timeout_seconds=request.timeout_seconds,
        stop_sequences=list(request.stop_sequences),
    )

    return OutboundLLMRequest(
        request=outbound_request,
        target_provider=normalized_provider,
        scrubbed_user_message_count=scrubbed_user_count,
    )
