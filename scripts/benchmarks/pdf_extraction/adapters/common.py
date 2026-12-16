"""Shared normalized schema for PDF extraction benchmark adapters."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


def _require_finite(value: float, name: str) -> float:
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{name} must be finite.")
    return num


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """Normalized page-space bounding box in points."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "x0", _require_finite(self.x0, "x0"))
        object.__setattr__(self, "y0", _require_finite(self.y0, "y0"))
        object.__setattr__(self, "x1", _require_finite(self.x1, "x1"))
        object.__setattr__(self, "y1", _require_finite(self.y1, "y1"))

    def to_dict(self) -> dict[str, float]:
        """Serialize to JSON-compatible dict."""
        return {"x0": self.x0, "y0": self.y0, "x1": self.x1, "y1": self.y1}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BoundingBox:
        """Deserialize from dict."""
        return cls(
            x0=float(data["x0"]),
            y0=float(data["y0"]),
            x1=float(data["x1"]),
            y1=float(data["y1"]),
        )


@dataclass(frozen=True, slots=True)
class TextBlock:
    """Ordered extracted text unit with provenance metadata."""

    block_id: str
    page_number: int
    order_index: int
    block_type: str
    text: str
    bbox: BoundingBox | None = None
    heading_level: int | None = None
    reading_column: int | None = None

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("page_number must be >= 1.")
        if self.order_index < 0:
            raise ValueError("order_index must be >= 0.")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return {
            "block_id": self.block_id,
            "page_number": self.page_number,
            "order_index": self.order_index,
            "block_type": self.block_type,
            "text": self.text,
            "bbox": self.bbox.to_dict() if self.bbox is not None else None,
            "heading_level": self.heading_level,
            "reading_column": self.reading_column,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TextBlock:
        """Deserialize from dict."""
        raw_bbox = data.get("bbox")
        return cls(
            block_id=str(data["block_id"]),
            page_number=int(data["page_number"]),
            order_index=int(data["order_index"]),
            block_type=str(data["block_type"]),
            text=str(data["text"]),
            bbox=BoundingBox.from_dict(raw_bbox) if isinstance(raw_bbox, dict) else None,
            heading_level=data.get("heading_level"),
            reading_column=data.get("reading_column"),
        )


@dataclass(frozen=True, slots=True)
class TableCell:
    """Single cell inside a structured extracted table."""

    row: int
    col: int
    text: str
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False

    def __post_init__(self) -> None:
        if self.row < 0 or self.col < 0:
            raise ValueError("row and col must be >= 0.")
        if self.row_span < 1 or self.col_span < 1:
            raise ValueError("row_span and col_span must be >= 1.")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return {
            "row": self.row,
            "col": self.col,
            "text": self.text,
            "row_span": self.row_span,
            "col_span": self.col_span,
            "is_header": self.is_header,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TableCell:
        """Deserialize from dict."""
        return cls(
            row=int(data["row"]),
            col=int(data["col"]),
            text=str(data["text"]),
            row_span=int(data.get("row_span", 1)),
            col_span=int(data.get("col_span", 1)),
            is_header=bool(data.get("is_header", False)),
        )


@dataclass(frozen=True, slots=True)
class ExtractedTable:
    """Normalized structural table with explicit rows, columns, and cells."""

    table_id: str
    page_number: int
    order_index: int
    num_rows: int
    num_cols: int
    cells: list[TableCell] = field(default_factory=list)
    caption: str | None = None
    bbox: BoundingBox | None = None

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("page_number must be >= 1.")
        if self.num_rows < 0 or self.num_cols < 0:
            raise ValueError("num_rows and num_cols must be non-negative.")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return {
            "table_id": self.table_id,
            "page_number": self.page_number,
            "order_index": self.order_index,
            "num_rows": self.num_rows,
            "num_cols": self.num_cols,
            "cells": [cell.to_dict() for cell in self.cells],
            "caption": self.caption,
            "bbox": self.bbox.to_dict() if self.bbox is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtractedTable:
        """Deserialize from dict."""
        raw_bbox = data.get("bbox")
        return cls(
            table_id=str(data["table_id"]),
            page_number=int(data["page_number"]),
            order_index=int(data["order_index"]),
            num_rows=int(data["num_rows"]),
            num_cols=int(data["num_cols"]),
            cells=[TableCell.from_dict(c) for c in data.get("cells", [])],
            caption=data.get("caption"),
            bbox=BoundingBox.from_dict(raw_bbox) if isinstance(raw_bbox, dict) else None,
        )


@dataclass(frozen=True, slots=True)
class ExtractedFigure:
    """Normalized figure or diagram reference on a page."""

    figure_id: str
    page_number: int
    order_index: int
    image_ref: str | None = None
    caption: str | None = None
    nearby_text: str | None = None
    ocr_text: str | None = None
    bbox: BoundingBox | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return {
            "figure_id": self.figure_id,
            "page_number": self.page_number,
            "order_index": self.order_index,
            "image_ref": self.image_ref,
            "caption": self.caption,
            "nearby_text": self.nearby_text,
            "ocr_text": self.ocr_text,
            "bbox": self.bbox.to_dict() if self.bbox is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtractedFigure:
        """Deserialize from dict."""
        raw_bbox = data.get("bbox")
        return cls(
            figure_id=str(data["figure_id"]),
            page_number=int(data["page_number"]),
            order_index=int(data["order_index"]),
            image_ref=data.get("image_ref"),
            caption=data.get("caption"),
            nearby_text=data.get("nearby_text"),
            ocr_text=data.get("ocr_text"),
            bbox=BoundingBox.from_dict(raw_bbox) if isinstance(raw_bbox, dict) else None,
        )


@dataclass(frozen=True, slots=True)
class ExtractedPage:
    """Normalized extraction output for one 1-based source PDF page."""

    page_number: int
    text_source: str
    blocks: list[TextBlock] = field(default_factory=list)
    tables: list[ExtractedTable] = field(default_factory=list)
    figures: list[ExtractedFigure] = field(default_factory=list)
    ocr_used: bool | None = None
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("page_number must be >= 1.")

    def full_text(self) -> str:
        """Concatenate ordered block text cleanly without rewriting symbols."""
        return "\n".join(b.text for b in sorted(self.blocks, key=lambda blk: blk.order_index))

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return {
            "page_number": self.page_number,
            "text_source": self.text_source,
            "blocks": [blk.to_dict() for blk in self.blocks],
            "tables": [tbl.to_dict() for tbl in self.tables],
            "figures": [fig.to_dict() for fig in self.figures],
            "ocr_used": self.ocr_used,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtractedPage:
        """Deserialize from dict."""
        return cls(
            page_number=int(data["page_number"]),
            text_source=str(data.get("text_source", "native")),
            blocks=[TextBlock.from_dict(b) for b in data.get("blocks", [])],
            tables=[ExtractedTable.from_dict(t) for t in data.get("tables", [])],
            figures=[ExtractedFigure.from_dict(f) for f in data.get("figures", [])],
            ocr_used=(data.get("ocr_used") if isinstance(data.get("ocr_used"), bool) else None),
            warnings=[str(w) for w in data.get("warnings", [])],
        )


@dataclass(frozen=True, slots=True)
class DocumentExtractionResult:
    """Common document-level benchmark output returned by both parser adapters."""

    doc_id: str
    backend: str
    source_page_count: int
    pages: list[ExtractedPage] = field(default_factory=list)
    failed_pages: list[int] = field(default_factory=list)
    error: str | None = None
    init_seconds: float = 0.0
    conversion_seconds: float = 0.0
    extra_metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.source_page_count < 0:
            raise ValueError("source_page_count must be >= 0.")

    @property
    def extracted_page_numbers(self) -> set[int]:
        """Return valid extracted 1-based page numbers without failed pages."""
        failed = set(self.failed_pages)
        return {
            p.page_number
            for p in self.pages
            if 1 <= p.page_number <= self.source_page_count and p.page_number not in failed
        }

    @property
    def missing_pages(self) -> list[int]:
        """Return 1-based source pages missing from valid extraction output."""
        if self.source_page_count <= 0:
            return []
        present = self.extracted_page_numbers
        return [p for p in range(1, self.source_page_count + 1) if p not in present]

    @property
    def page_coverage_ratio(self) -> float:
        """Compute valid page coverage ratio in [0.0, 1.0]; zero if document failed."""
        if self.error or self.source_page_count <= 0:
            return 0.0
        return len(self.extracted_page_numbers) / self.source_page_count

    def to_dict(self) -> dict[str, Any]:
        """Serialize full extraction payload (for local untracked benchmark use only)."""
        return {
            "doc_id": self.doc_id,
            "backend": self.backend,
            "source_page_count": self.source_page_count,
            "pages": [p.to_dict() for p in self.pages],
            "failed_pages": list(self.failed_pages),
            "error": self.error,
            "init_seconds": self.init_seconds,
            "conversion_seconds": self.conversion_seconds,
            "extra_metadata": dict(self.extra_metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DocumentExtractionResult:
        """Deserialize from dict."""
        return cls(
            doc_id=str(data["doc_id"]),
            backend=str(data["backend"]),
            source_page_count=int(data["source_page_count"]),
            pages=[ExtractedPage.from_dict(p) for p in data.get("pages", [])],
            failed_pages=[int(x) for x in data.get("failed_pages", [])],
            error=data.get("error"),
            init_seconds=float(data.get("init_seconds", 0.0)),
            conversion_seconds=float(data.get("conversion_seconds", 0.0)),
            extra_metadata=dict(data.get("extra_metadata", {})),
        )
