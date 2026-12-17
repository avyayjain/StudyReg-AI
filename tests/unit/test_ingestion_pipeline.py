"""Offline unit tests for structure reconstruction, chunking and local provider guards."""

from __future__ import annotations

import pytest

from studyreg.ingestion.chunking import chunk_reconstructed_document
from studyreg.ingestion.reconstruction import reconstruct_document
from studyreg.providers.document_parser import MockDocumentParserProvider
from studyreg.providers.document_parser.schemas import ExtractionConfiguration
from studyreg.providers.embeddings import LocalEmbeddingProvider
from studyreg.providers.exceptions import ProviderExecutionError

pytestmark = pytest.mark.unit


def test_reconstruction_preserves_headings_paragraphs_and_tables(tmp_path) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-1.7\nmock")
    result = MockDocumentParserProvider(page_count=3).extract(
        source,
        ExtractionConfiguration(
            source_document_id="DOC-001",
            source_document_version_id="VER-001",
            source_page_count_hint=3,
        ),
    )
    reconstructed = reconstruct_document(result)

    assert reconstructed.sections
    assert reconstructed.paragraphs
    assert reconstructed.tables
    assert reconstructed.tables[0].markdown_text
    assert reconstructed.tables[0].structured_data["rows"]
    assert reconstructed.tables[0].structured_data["headers"] == [0]


def test_chunking_is_deterministic_and_preserves_provenance(tmp_path) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-1.7\nmock")
    result = MockDocumentParserProvider(page_count=2).extract(
        source,
        ExtractionConfiguration(
            source_document_id="DOC-002",
            source_page_count_hint=2,
        ),
    )
    reconstructed = reconstruct_document(result)
    first = chunk_reconstructed_document(
        reconstructed,
        source_document_id="DOC-002",
        target_words=650,
        overlap_words=80,
    )
    second = chunk_reconstructed_document(
        reconstructed,
        source_document_id="DOC-002",
        target_words=650,
        overlap_words=80,
    )

    assert first == second
    assert first.chunks
    assert [chunk.chunk_index for chunk in first.chunks] == list(range(len(first.chunks)))
    assert all(chunk.page_start >= 1 for chunk in first.chunks)
    assert all(chunk.page_end >= chunk.page_start for chunk in first.chunks)
    assert all(chunk.elements for chunk in first.chunks)


def test_chunking_rejects_invalid_limits(tmp_path) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-1.7\nmock")
    result = MockDocumentParserProvider(page_count=1).extract(
        source,
        ExtractionConfiguration(
            source_document_id="DOC-003",
            source_page_count_hint=1,
        ),
    )
    reconstructed = reconstruct_document(result)
    try:
        chunk_reconstructed_document(
            reconstructed,
            source_document_id="DOC-003",
            target_words=0,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("target_words=0 must be rejected")


def test_local_embedding_provider_fails_explicitly_when_runtime_missing(
    monkeypatch,
) -> None:
    from studyreg.providers.embeddings import local as local_module

    monkeypatch.setattr(
        local_module.importlib,
        "import_module",
        lambda _name: (_ for _ in ()).throw(ImportError("missing")),
    )
    provider = LocalEmbeddingProvider()
    try:
        provider.embed_query("Wie viele ECTS?")
    except ProviderExecutionError as exc:
        assert exc.error_code == "LOCAL_EMBEDDING_RUNTIME_UNAVAILABLE"
    else:
        raise AssertionError("Missing runtime must fail explicitly")
