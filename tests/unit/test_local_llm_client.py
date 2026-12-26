"""Unit tests for LlamaCppLLMClient and local LLM factory integration."""

from __future__ import annotations

import json
import time
import types
import uuid
from pathlib import Path

import pytest
from pydantic import SecretStr

from studyreg.config import Settings
from studyreg.providers import LlamaCppLLMClient, LLMClient, create_llm_client
from studyreg.providers.exceptions import ProviderExecutionError, ProviderTimeoutError
from studyreg.providers.schemas import LLMGenerationRequest, LLMMessage
from studyreg.qa.provider import LLMAnswerGenerationProvider
from studyreg.qa.schemas import EvidenceItem


def _req(prompt: str = "Wie viele Versuche?", timeout: float = 5.0) -> LLMGenerationRequest:
    return LLMGenerationRequest(
        system_prompt="Return strict JSON.",
        messages=[LLMMessage(role="user", content=prompt)],
        context_chunks=[],
        temperature=0.0,
        max_tokens=128,
        timeout_seconds=timeout,
    )


def test_client_conforms_to_protocol_and_is_lazy(tmp_path: Path) -> None:
    client = LlamaCppLLMClient(model_path=tmp_path / "missing.gguf", n_threads=2)
    assert isinstance(client, LLMClient)
    assert client.provider_id == "local"
    assert client.model_id == "missing.gguf"
    assert client._model is None


def test_missing_model_and_missing_runtime_errors(tmp_path: Path, monkeypatch) -> None:
    import studyreg.providers.llm.local as local_llm_mod

    missing = LlamaCppLLMClient(model_path=tmp_path / "nope.gguf")
    with pytest.raises(ProviderExecutionError) as exc1:
        missing.generate(_req())
    assert exc1.value.error_code == "LOCAL_LLM_MODEL_UNAVAILABLE"

    dummy_gguf = tmp_path / "model.gguf"
    dummy_gguf.write_bytes(b"GGUF")
    real_import = local_llm_mod.importlib.import_module

    def _block(name: str, package: str | None = None):
        if name == "llama_cpp":
            raise ImportError("blocked")
        return real_import(name, package)

    monkeypatch.setattr(local_llm_mod.importlib, "import_module", _block)
    client = LlamaCppLLMClient(model_path=dummy_gguf)
    with pytest.raises(ProviderExecutionError) as exc2:
        client.generate(_req())
    assert exc2.value.error_code == "LOCAL_LLM_RUNTIME_UNAVAILABLE"


def test_corrupt_load_and_inference_failure(tmp_path: Path, monkeypatch) -> None:
    import studyreg.providers.llm.local as local_llm_mod

    dummy = tmp_path / "bad.gguf"
    dummy.write_bytes(b"not-a-gguf")

    def _bad_init(**_kwargs):
        raise ValueError("corrupt GGUF header")

    monkeypatch.setattr(
        local_llm_mod.importlib,
        "import_module",
        lambda name, package=None: types.SimpleNamespace(Llama=_bad_init),
    )
    c1 = LlamaCppLLMClient(model_path=dummy)
    with pytest.raises(ProviderExecutionError) as exc1:
        c1.generate(_req())
    assert exc1.value.error_code == "LOCAL_LLM_MODEL_LOAD_FAILED"

    class _FailInfer:
        def __init__(self, **_kwargs) -> None:
            pass

        def create_chat_completion(self, **_kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(
        local_llm_mod.importlib,
        "import_module",
        lambda name, package=None: types.SimpleNamespace(Llama=_FailInfer),
    )
    c2 = LlamaCppLLMClient(model_path=dummy)
    with pytest.raises(ProviderExecutionError) as exc2:
        c2.generate(_req())
    assert exc2.value.error_code == "LOCAL_LLM_INFERENCE_FAILED"


def test_timeout_and_busy_gate_fail_fast(tmp_path: Path, monkeypatch) -> None:
    import studyreg.providers.llm.local as local_llm_mod

    dummy = tmp_path / "slow.gguf"
    dummy.write_bytes(b"GGUF")

    class _SlowLlama:
        def __init__(self, **_kwargs) -> None:
            pass

        def create_chat_completion(self, **_kwargs):
            time.sleep(0.35)
            return {"choices": [{"message": {"content": "late"}, "finish_reason": "stop"}]}

    monkeypatch.setattr(
        local_llm_mod.importlib,
        "import_module",
        lambda name, package=None: types.SimpleNamespace(Llama=_SlowLlama),
    )
    client = LlamaCppLLMClient(model_path=dummy, max_inflight=1)
    with pytest.raises(ProviderTimeoutError) as exc1:
        client.generate(_req(timeout=0.05))
    assert exc1.value.error_code == "LOCAL_LLM_TIMEOUT"

    with pytest.raises(ProviderTimeoutError) as exc2:
        client.generate(_req(timeout=0.05))
    assert exc2.value.error_code == "LOCAL_LLM_WORKER_BUSY"
    time.sleep(0.4)


def test_valid_generation_enforces_cpu_only_and_parses_qa_json(tmp_path: Path, monkeypatch) -> None:
    import studyreg.providers.llm.local as local_llm_mod

    dummy = tmp_path / "qwen.gguf"
    dummy.write_bytes(b"GGUF")
    cid = uuid.uuid4()
    seen_kwargs: dict[str, object] = {}

    class _OkLlama:
        def __init__(self, **kwargs) -> None:
            seen_kwargs.update(kwargs)

        def create_chat_completion(self, **_kwargs):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "status": "answered",
                                    "answer": "Maximal zwei Wiederholungen (§ 14 Abs. 2).",
                                    "cited_chunk_ids": [str(cid)],
                                    "abstention_reason": None,
                                }
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
            }

    monkeypatch.setattr(
        local_llm_mod.importlib,
        "import_module",
        lambda name, package=None: types.SimpleNamespace(Llama=_OkLlama),
    )
    client = LlamaCppLLMClient(model_path=dummy, n_threads=4)
    provider = LLMAnswerGenerationProvider(client)
    ev = EvidenceItem(
        evidence_id="C1",
        chunk_id=cid,
        source_document_id=uuid.uuid4(),
        regulation_id=uuid.uuid4(),
        regulation_version_id=uuid.uuid4(),
        institution_id=uuid.uuid4(),
        study_program_id=uuid.uuid4(),
        section_id=None,
        content="§ 14 Abs. 2: Jede Prüfung darf höchstens zweimal wiederholt werden.",
        sanitized_context_text=(
            "§ 14 Abs. 2: Jede Prüfung darf höchstens zweimal wiederholt werden."
        ),
        language="de",
        page_start=4,
        page_end=4,
        rrf_score=0.03,
        rerank_score=4.2,
        rank=1,
    )
    draft = provider.generate_answer(question="Wie oft darf ich wiederholen?", evidence=[ev])
    assert seen_kwargs["n_gpu_layers"] == 0
    assert seen_kwargs["n_threads"] == 4
    assert draft.status == "answered"
    assert draft.cited_chunk_ids == (cid,)
    assert draft.provider_id == "local"


def test_factory_returns_llama_cpp_client_for_local() -> None:
    cfg = Settings(
        _env_file=None,
        SECRET_KEY=SecretStr("unit-test-secret-key"),
        DATABASE_PASS=SecretStr("unit-db-pass"),
        MIGRATION_PASS=SecretStr("unit-mig-pass"),
        LLM_PROVIDER="local",
        LLM_MODEL="models/qwen2.5-1.5b-instruct-q4_k_m.gguf",
    )
    client = create_llm_client(cfg)
    assert isinstance(client, LlamaCppLLMClient)
    assert client.provider_id == "local"
