"""Normalized benchmark extraction schemas and backend adapter exports."""

from __future__ import annotations

from scripts.benchmarks.pdf_extraction.adapters.common import (
    BoundingBox,
    DocumentExtractionResult,
    ExtractedFigure,
    ExtractedPage,
    ExtractedTable,
    TableCell,
    TextBlock,
)

__all__ = [
    "BoundingBox",
    "DocumentExtractionResult",
    "ExtractedFigure",
    "ExtractedPage",
    "ExtractedTable",
    "TableCell",
    "TextBlock",
]
