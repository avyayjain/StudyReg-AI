"""Safe lazy local embedding provider with no download or model import at module load."""

from __future__ import annotations

import importlib
from collections.abc import Sequence

from studyreg.providers.embeddings.base import BaseEmbeddingProvider
from studyreg.providers.exceptions import ProviderExecutionError
from studyreg.providers.schemas import TokenUsage


class LocalEmbeddingProvider(BaseEmbeddingProvider):
    """Lazy local SentenceTransformer-compatible provider; never downloads models."""

    def __init__(
        self,
        *,
        model_id: str = "intfloat/multilingual-e5-small",
        model_revision: str | None = None,
        dimensions: int = 384,
        device: str = "cpu",
        batch_size: int = 32,
        model_cache_dir: str | None = None,
    ) -> None:
        super().__init__(provider_id="local", model_id=model_id, dimensions=dimensions)
        if device not in {"cpu", "cuda", "auto"}:
            raise ProviderExecutionError(
                "Local embedding device must be cpu, cuda or auto.",
                provider="local",
                error_code="INVALID_EMBEDDING_DEVICE",
            )
        if isinstance(batch_size, bool) or batch_size < 1 or batch_size > 32:
            raise ProviderExecutionError(
                "Local embedding batch size must be between 1 and 32.",
                provider="local",
                error_code="INVALID_EMBEDDING_BATCH_SIZE",
            )
        self._model_revision = model_revision
        self._device = "cpu" if device in {"cpu", "auto"} else device
        self._batch_size = batch_size
        self._model_cache_dir = model_cache_dir
        self._model: object | None = None

    def _load_model(self) -> object:
        if self._model is not None:
            return self._model
        try:
            module = importlib.import_module("sentence_transformers")
        except ImportError as exc:
            raise ProviderExecutionError(
                "Local embedding runtime is unavailable.",
                provider="local",
                error_code="LOCAL_EMBEDDING_RUNTIME_UNAVAILABLE",
            ) from exc
        sentence_transformer = getattr(module, "SentenceTransformer", None)
        if sentence_transformer is None:
            raise ProviderExecutionError(
                "SentenceTransformer runtime is unavailable.",
                provider="local",
                error_code="LOCAL_EMBEDDING_RUNTIME_UNAVAILABLE",
            )
        try:
            kwargs: dict[str, object] = {
                "device": self._device,
                "local_files_only": True,
            }
            if self._model_cache_dir:
                kwargs["cache_folder"] = self._model_cache_dir
            if self._model_revision:
                kwargs["revision"] = self._model_revision
            model_path = self.model_id
            self._model = sentence_transformer(model_path, **kwargs)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ProviderExecutionError(
                "Local embedding model files are unavailable or incompatible.",
                provider="local",
                error_code="LOCAL_EMBEDDING_MODEL_UNAVAILABLE",
            ) from exc
        return self._model

    def _embed_query_raw(self, query: str) -> tuple[Sequence[float], TokenUsage | None]:
        model = self._load_model()
        encoded = model.encode(  # type: ignore[attr-defined]
            f"query: {query}",
            batch_size=self._batch_size,
            convert_to_numpy=True,
        )
        vector = [float(value) for value in encoded.tolist()]
        return vector, None

    def _embed_documents_raw(
        self,
        texts: Sequence[str],
    ) -> tuple[Sequence[Sequence[float]], TokenUsage | None]:
        model = self._load_model()
        prefixed = [f"passage: {text}" for text in texts]
        encoded = model.encode(  # type: ignore[attr-defined]
            prefixed,
            batch_size=self._batch_size,
            convert_to_numpy=True,
        )
        vectors = [[float(value) for value in row.tolist()] for row in encoded]
        return vectors, None
