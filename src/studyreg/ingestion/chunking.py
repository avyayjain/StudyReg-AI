"""Deterministic structure-aware chunk construction."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from studyreg.ingestion.reconstruction import ReconstructedDocument


@dataclass(frozen=True, slots=True)
class ChunkElementRecord:
    element_type: str
    element_key: str
    element_order: int


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    id: uuid.UUID
    key: str
    section_key: str | None
    content: str
    language: str
    chunk_index: int
    page_start: int
    page_end: int
    token_count: int
    chunk_metadata: dict[str, object]
    elements: tuple[ChunkElementRecord, ...]


@dataclass(frozen=True, slots=True)
class ChunkingResult:
    chunks: tuple[ChunkRecord, ...]


def _detect_language(text: str) -> str:
    german_markers = ("§", "ä", "ö", "ü", "ß", "der ", "die ", "das ", "prüfung")
    lower = text.lower()
    if sum(marker in lower for marker in german_markers) >= 2:
        return "de"
    return "en"


def _stable_uuid(source_document_id: str, key: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"studyreg://{source_document_id}/chunk/{key}")


def _split_words(text: str, *, max_words: int, overlap_words: int) -> tuple[str, ...]:
    words = text.split()
    if len(words) <= max_words:
        return (text,) if text.strip() else ()
    pieces: list[str] = []
    start = 0
    while start < len(words):
        end = min(start + max_words, len(words))
        piece = " ".join(words[start:end]).strip()
        if piece:
            pieces.append(piece)
        if end >= len(words):
            break
        start = max(0, end - overlap_words)
    return tuple(pieces)


def chunk_reconstructed_document(
    reconstructed: ReconstructedDocument,
    *,
    source_document_id: str,
    target_words: int = 650,
    overlap_words: int = 80,
) -> ChunkingResult:
    """Create deterministic retrieval chunks and exact paragraph/table provenance."""
    if target_words <= 0:
        raise ValueError("target_words must be positive.")
    if overlap_words < 0 or overlap_words >= target_words:
        raise ValueError("overlap_words must be non-negative and smaller than target_words.")

    records: list[ChunkRecord] = []
    sources: list[tuple[str, str, str, str | None, int, dict[str, object]]] = []
    for paragraph in reconstructed.paragraphs:
        visual_regions: list[dict[str, object]] = []
        if paragraph.bounding_box is not None:
            visual_regions.append(
                {
                    "page_number": paragraph.page_number,
                    "element_type": "paragraph",
                    "element_id": str(paragraph.id),
                    "coordinate_system": paragraph.bounding_box.get(
                        "coordinate_system", "pdf_points_top_left"
                    ),
                    "x0": paragraph.bounding_box["x0"],
                    "y0": paragraph.bounding_box["y0"],
                    "x1": paragraph.bounding_box["x1"],
                    "y1": paragraph.bounding_box["y1"],
                }
            )
        sources.append(
            (
                "paragraph",
                paragraph.key,
                paragraph.text,
                paragraph.section_key,
                paragraph.page_number,
                {
                    "source_kind": "paragraph",
                    "source_element_id": str(paragraph.id),
                    "visual_regions": visual_regions,
                },
            )
        )
    for table in reconstructed.tables:
        table_regions: list[dict[str, object]] = []
        raw_bbox = table.extraction_metadata.get("bounding_box")
        if isinstance(raw_bbox, dict) and {"x0", "y0", "x1", "y1"} <= raw_bbox.keys():
            table_regions.append(
                {
                    "page_number": table.page_number,
                    "element_type": "table",
                    "element_id": str(table.id),
                    "coordinate_system": raw_bbox.get("coordinate_system", "pdf_points_top_left"),
                    "x0": raw_bbox["x0"],
                    "y0": raw_bbox["y0"],
                    "x1": raw_bbox["x1"],
                    "y1": raw_bbox["y1"],
                }
            )
        sources.append(
            (
                "table",
                table.key,
                table.markdown_text,
                table.section_key,
                table.page_number,
                {
                    "source_kind": "table",
                    "source_element_id": str(table.id),
                    "table_caption": table.caption,
                    "visual_regions": table_regions,
                },
            )
        )

    for element_type, element_key, text, section_key, page_number, metadata in sources:
        pieces = _split_words(text, max_words=target_words, overlap_words=overlap_words)
        for piece_index, piece in enumerate(pieces):
            chunk_index = len(records)
            chunk_key = f"{source_document_id}:{chunk_index}:{element_key}:{piece_index}"
            language = _detect_language(piece)
            records.append(
                ChunkRecord(
                    id=_stable_uuid(source_document_id, chunk_key),
                    key=chunk_key,
                    section_key=section_key,
                    content=piece,
                    language=language,
                    chunk_index=chunk_index,
                    page_start=page_number,
                    page_end=page_number,
                    token_count=len(piece.split()),
                    chunk_metadata={
                        **metadata,
                        "split_index": piece_index,
                        "split_count": len(pieces),
                        "element_type": element_type,
                    },
                    elements=(
                        ChunkElementRecord(
                            element_type=element_type,
                            element_key=element_key,
                            element_order=0,
                        ),
                    ),
                )
            )

    return ChunkingResult(chunks=tuple(records))
