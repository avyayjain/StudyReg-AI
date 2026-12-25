"""Real-model runtime readiness inspection (zero downloads, zero package installs)."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass

from studyreg.config import Settings
from studyreg.providers.embeddings.local import LocalEmbeddingProvider
from studyreg.providers.exceptions import ProviderExecutionError
from studyreg.retrieval.rerank.local import LocalCrossEncoderReranker


@dataclass(frozen=True, slots=True)
class ComponentReadinessRow:
    """Readiness status for one real-inference component."""

    component: str
    existing_implementation: str
    runtime_dependencies_available: bool
    runtime_detail: str
    model_files_available: bool
    tested_with_real_inference: bool
    notes: str


def inspect_runtime_readiness(settings: Settings | None = None) -> list[ComponentReadinessRow]:
    """Probe local ML runtime availability without downloading weights or modifying .venv."""
    st_spec = importlib.util.find_spec("sentence_transformers")
    torch_spec = importlib.util.find_spec("torch")
    llama_spec = importlib.util.find_spec("llama_cpp")

    st_installed = st_spec is not None
    torch_installed = torch_spec is not None
    runtime_ok = st_installed and torch_installed

    # 1. Embedding readiness
    emb_model_ok = False
    emb_model = settings.EMBEDDING_MODEL if settings else "intfloat/multilingual-e5-small"
    emb_note = (
        f"Configured model={emb_model}, "
        "384-dim, query:/passage: prefixes, local_files_only=True, batch_size<=32."
    )
    if runtime_ok:
        try:
            provider = LocalEmbeddingProvider(
                model_id=settings.EMBEDDING_MODEL if settings else "intfloat/multilingual-e5-small",
                dimensions=384,
                device="cpu",
            )
            provider._load_model()  # noqa: SLF001
            emb_model_ok = True
        except ProviderExecutionError as exc:
            emb_note += f" Missing local weights ({exc.error_code})."
    else:
        emb_note += " sentence_transformers/torch not installed in .venv."

    # 2. Reranker readiness
    rerank_model_ok = False
    rerank_note = (
        f"Configured model={settings.RERANKER_MODEL if settings else 'BAAI/bge-reranker-v2-m3'}, "
        "CPU-first, max_inflight=1 concurrency gate, deterministic RRF fallback on error/timeout."
    )
    if runtime_ok:
        try:
            reranker = LocalCrossEncoderReranker(
                model_name=settings.RERANKER_MODEL if settings else "BAAI/bge-reranker-v2-m3",
                device="cpu",
            )
            reranker._load_model()  # noqa: SLF001
            rerank_model_ok = True
        except ProviderExecutionError as exc:
            rerank_note += f" Missing local weights ({exc.error_code})."
    else:
        rerank_note += " sentence_transformers/torch not installed in .venv."

    # 3. Answer generation readiness
    llm_runtime_ok = llama_spec is not None
    llm_note = (
        "MockLLMClient implemented behind LLMClient & AnswerGenerationProvider. "
        "Recommended minimal CPU-first local adapter: llama-cpp-python with quantized GGUF "
        "(e.g., Qwen2.5-3B-Instruct Q4_K_M, ~2.1 GB disk, CPU-compatible within 16 GB RAM / "
        "10 GB disk budget). Not installed or downloaded."
    )

    return [
        ComponentReadinessRow(
            component="Embedding",
            existing_implementation="LocalEmbeddingProvider (local_files_only=True)",
            runtime_dependencies_available=runtime_ok,
            runtime_detail="sentence_transformers + torch" if runtime_ok else "Not installed",
            model_files_available=emb_model_ok,
            tested_with_real_inference=False,
            notes=emb_note,
        ),
        ComponentReadinessRow(
            component="Reranker",
            existing_implementation="LocalCrossEncoderReranker (local_files_only=True)",
            runtime_dependencies_available=runtime_ok,
            runtime_detail="sentence_transformers + torch" if runtime_ok else "Not installed",
            model_files_available=rerank_model_ok,
            tested_with_real_inference=False,
            notes=rerank_note,
        ),
        ComponentReadinessRow(
            component="Answer generation",
            existing_implementation="MockLLMClient + LLMAnswerGenerationProvider",
            runtime_dependencies_available=llm_runtime_ok,
            runtime_detail="llama_cpp installed"
            if llm_runtime_ok
            else "Mock only (no local GGUF runtime)",
            model_files_available=False,
            tested_with_real_inference=False,
            notes=llm_note,
        ),
    ]
