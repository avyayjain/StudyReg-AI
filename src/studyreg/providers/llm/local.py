"""Lazy, CPU-first local llama.cpp GGUF client implementing LLMClient."""

from __future__ import annotations

import importlib
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any

from studyreg.providers.exceptions import ProviderExecutionError, ProviderTimeoutError
from studyreg.providers.schemas import LLMGenerationRequest, LLMGenerationResponse, TokenUsage


class LlamaCppLLMClient:
    """Single-instance, CPU-only GGUF client behind the existing LLMClient protocol."""

    def __init__(
        self,
        *,
        model_path: str | Path,
        model_id: str | None = None,
        n_ctx: int = 4096,
        n_threads: int = 4,
        n_batch: int = 512,
        max_inflight: int = 1,
    ) -> None:
        raw_path = str(model_path).strip()
        if not raw_path:
            raise ValueError("model_path must not be empty.")
        if isinstance(n_ctx, bool) or n_ctx < 256:
            raise ValueError("n_ctx must be an integer >= 256.")
        if isinstance(n_threads, bool) or n_threads < 1:
            raise ValueError("n_threads must be a positive integer.")
        if isinstance(n_batch, bool) or n_batch < 1:
            raise ValueError("n_batch must be a positive integer.")
        if isinstance(max_inflight, bool) or max_inflight < 1:
            raise ValueError("max_inflight must be at least 1.")

        self._provider_id = "local"
        self._model_path = Path(raw_path)
        self._model_id = (model_id or self._model_path.name).strip()
        self._n_ctx = n_ctx
        self._n_threads = n_threads
        self._n_batch = n_batch
        self._model: Any = None
        self._model_lock = threading.Lock()
        self._inflight_gate = threading.Semaphore(max_inflight)
        self._executor = ThreadPoolExecutor(
            max_workers=max_inflight,
            thread_name_prefix="studyreg-local-llm",
        )

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def model_path(self) -> Path:
        return self._model_path

    def _load_model(self) -> Any:
        with self._model_lock:
            if self._model is not None:
                return self._model
            if not self._model_path.exists() or not self._model_path.is_file():
                raise ProviderExecutionError(
                    "Local GGUF model file is unavailable.",
                    provider=self._provider_id,
                    error_code="LOCAL_LLM_MODEL_UNAVAILABLE",
                )
            try:
                module = importlib.import_module("llama_cpp")
            except ImportError as exc:
                raise ProviderExecutionError(
                    "Local llama.cpp runtime is unavailable.",
                    provider=self._provider_id,
                    error_code="LOCAL_LLM_RUNTIME_UNAVAILABLE",
                ) from exc
            llama_cls = getattr(module, "Llama", None)
            if llama_cls is None:
                raise ProviderExecutionError(
                    "Llama class is unavailable in llama_cpp runtime.",
                    provider=self._provider_id,
                    error_code="LOCAL_LLM_RUNTIME_UNAVAILABLE",
                )
            try:
                # Enforce CPU-only execution (n_gpu_layers=0) for 2 GB MX330 safety.
                self._model = llama_cls(
                    model_path=str(self._model_path),
                    n_ctx=self._n_ctx,
                    n_threads=self._n_threads,
                    n_batch=self._n_batch,
                    n_gpu_layers=0,
                    verbose=False,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                raise ProviderExecutionError(
                    "Local GGUF model failed to load.",
                    provider=self._provider_id,
                    error_code="LOCAL_LLM_MODEL_LOAD_FAILED",
                ) from exc
            return self._model

    def _run_chat_completion(self, request: LLMGenerationRequest) -> LLMGenerationResponse:
        model = self._load_model()
        messages: list[dict[str, str]] = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        for msg in request.messages:
            messages.append({"role": msg.role, "content": msg.content})

        kwargs: dict[str, Any] = {
            "messages": messages,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.system_prompt and "strict json" in request.system_prompt.lower():
            kwargs["response_format"] = {"type": "json_object"}

        try:
            result = model.create_chat_completion(**kwargs)
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            raise ProviderExecutionError(
                "Local LLM inference failed.",
                provider=self._provider_id,
                error_code="LOCAL_LLM_INFERENCE_FAILED",
            ) from exc

        choices = result.get("choices") if isinstance(result, dict) else None
        if not choices or not isinstance(choices, list):
            raise ProviderExecutionError(
                "Local LLM returned empty choices.",
                provider=self._provider_id,
                error_code="LOCAL_LLM_INVALID_OUTPUT",
            )
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ProviderExecutionError(
                "Local LLM returned empty text content.",
                provider=self._provider_id,
                error_code="LOCAL_LLM_INVALID_OUTPUT",
            )

        usage_raw = result.get("usage") if isinstance(result, dict) else None
        usage: TokenUsage | None = None
        if isinstance(usage_raw, dict):
            pt = usage_raw.get("prompt_tokens")
            ct = usage_raw.get("completion_tokens")
            tt = usage_raw.get("total_tokens")
            if all(isinstance(v, int) and v >= 0 for v in (pt, ct, tt)):
                usage = TokenUsage(prompt_tokens=pt, completion_tokens=ct, total_tokens=tt)

        return LLMGenerationResponse(
            text=text.strip(),
            provider_id=self._provider_id,
            model_id=self._model_id,
            finish_reason=first.get("finish_reason") if isinstance(first, dict) else None,
            usage=usage,
        )

    def generate(self, request: LLMGenerationRequest) -> LLMGenerationResponse:
        timeout = float(request.timeout_seconds)
        if not math.isfinite(timeout) or timeout <= 0.0:
            raise ValueError("timeout_seconds must be positive and finite.")
        if not self._inflight_gate.acquire(blocking=False):
            raise ProviderTimeoutError(
                "Local LLM worker is busy from a prior timed-out inference.",
                provider=self._provider_id,
                error_code="LOCAL_LLM_WORKER_BUSY",
            )
        future = self._executor.submit(self._run_chat_completion, request)
        future.add_done_callback(lambda _fut: self._inflight_gate.release())
        try:
            return future.result(timeout=timeout)
        except FutureTimeoutError as exc:
            raise ProviderTimeoutError(
                "Local LLM wait timeout exceeded.",
                provider=self._provider_id,
                error_code="LOCAL_LLM_TIMEOUT",
            ) from exc
