"""PyMuPDF + Tesseract baseline extraction adapter for Phase 1E-A benchmark."""

from __future__ import annotations

import importlib.metadata as md
import os
import time
from pathlib import Path
from typing import Any

from scripts.benchmarks.pdf_extraction.adapters.common import (
    BoundingBox,
    DocumentExtractionResult,
    ExtractedFigure,
    ExtractedPage,
    ExtractedTable,
    TableCell,
    TextBlock,
)
from scripts.benchmarks.pdf_extraction.environment import (
    check_ocr_prerequisites,
    inspect_tesseract,
)

NATIVE_MIN_ALNUM_CHARS = 40
OCR_DPI = 300


def get_pymupdf_page_count(pdf_path: Path) -> int:
    """Inspect source PDF page count using PyMuPDF."""
    import pymupdf as fitz

    with fitz.open(pdf_path) as doc:
        return int(doc.page_count)


def _extract_block_text(block_dict: dict[str, Any]) -> str:
    lines_out: list[str] = []
    for line in block_dict.get("lines", []):
        spans = [str(span.get("text", "")) for span in line.get("spans", [])]
        joined = "".join(spans)
        if joined:
            lines_out.append(joined)
    return "\n".join(lines_out)


def _should_route_page_to_ocr(
    native_blocks: list[dict[str, Any]],
    image_count: int,
) -> tuple[bool, str]:
    total_text = "\n".join(_extract_block_text(b) for b in native_blocks if b.get("type") == 0)
    alnum_count = sum(1 for ch in total_text if ch.isalnum())
    if alnum_count < NATIVE_MIN_ALNUM_CHARS and image_count > 0:
        return True, "ocr"
    if alnum_count >= NATIVE_MIN_ALNUM_CHARS and image_count > 0:
        return False, "mixed_native_primary"
    if alnum_count < NATIVE_MIN_ALNUM_CHARS:
        return True, "low_text_fallback_ocr"
    return False, "native"


def _extract_tables_from_page(
    page: Any,
    *,
    doc_id: str,
    page_num: int,
) -> list[ExtractedTable]:
    extracted: list[ExtractedTable] = []
    finder = page.find_tables()
    tables = getattr(finder, "tables", []) if finder is not None else []
    for tbl_idx, tbl in enumerate(tables):
        rows = tbl.extract() or []
        header_names = set()
        if getattr(tbl, "header", None) is not None and getattr(tbl.header, "names", None):
            header_names = {str(n) for n in tbl.header.names if n is not None}

        num_rows = len(rows)
        num_cols = max((len(r) for r in rows), default=0)
        cells: list[TableCell] = []
        for r_idx, row in enumerate(rows):
            for c_idx, raw_val in enumerate(row):
                cell_text = "" if raw_val is None else str(raw_val)
                is_hdr = r_idx == 0 and (bool(header_names) or num_rows > 1)
                cells.append(
                    TableCell(
                        row=r_idx,
                        col=c_idx,
                        text=cell_text,
                        row_span=1,
                        col_span=1,
                        is_header=is_hdr,
                    )
                )
        raw_bbox = getattr(tbl, "bbox", None)
        bbox = (
            BoundingBox(raw_bbox[0], raw_bbox[1], raw_bbox[2], raw_bbox[3])
            if raw_bbox is not None and len(raw_bbox) == 4
            else None
        )
        extracted.append(
            ExtractedTable(
                table_id=f"{doc_id}-p{page_num}-t{tbl_idx}",
                page_number=page_num,
                order_index=tbl_idx,
                num_rows=num_rows,
                num_cols=num_cols,
                cells=cells,
                bbox=bbox,
            )
        )
    return extracted


class PyMuPDFTesseractBenchmarkAdapter:
    """Offline benchmark adapter wrapping PyMuPDF + Tesseract OCR."""

    def __init__(self, *, ocr_languages: str = "deu+eng", ocr_dpi: int = OCR_DPI) -> None:
        self.requested_ocr_languages = ocr_languages
        self.ocr_dpi = ocr_dpi
        self._tess_info = inspect_tesseract()
        self.active_ocr_languages = self._resolve_effective_ocr_languages()
        self.metadata: dict[str, Any] = {}

    def _resolve_effective_ocr_languages(self) -> str:
        if not self._tess_info.found:
            return ""
        requested = [
            part.strip() for part in self.requested_ocr_languages.split("+") if part.strip()
        ]
        available = [lang for lang in requested if lang in set(self._tess_info.languages)]
        return "+".join(available)

    def initialize(self) -> float:
        """Import PyMuPDF and verify Tesseract availability cleanly, returning init seconds."""
        t0 = time.perf_counter()
        import pymupdf as fitz

        try:
            fitz.TOOLS.set_small_glyph_heights(True)
        except Exception:
            pass
        if self._tess_info.tessdata_dir and not os.environ.get("TESSDATA_PREFIX"):
            os.environ["TESSDATA_PREFIX"] = self._tess_info.tessdata_dir

        try:
            pkg_ver = md.version("pymupdf")
        except md.PackageNotFoundError:
            pkg_ver = getattr(fitz, "VersionBind", "unknown")

        requested_langs = [
            part.strip() for part in self.requested_ocr_languages.split("+") if part.strip()
        ]
        ocr_check = check_ocr_prerequisites(self._tess_info, required_languages=requested_langs)
        init_s = time.perf_counter() - t0
        self.metadata = {
            "backend": "pymupdf_tesseract",
            "pymupdf_version": pkg_ver,
            "tesseract": self._tess_info.to_dict(),
            "requested_ocr_engine": "tesseract_cli",
            "active_ocr_engine": "tesseract_cli",
            "requested_ocr_languages": self.requested_ocr_languages,
            "active_ocr_languages": self.active_ocr_languages if ocr_check["ready"] else None,
            "ocr_prerequisites": ocr_check,
            "ocr_dpi": self.ocr_dpi,
        }
        return init_s

    def convert_document(
        self,
        *,
        doc_id: str,
        pdf_path: Path,
        expected_source_page_count: int | None = None,
        strict_ocr_prereq: bool = True,
    ) -> DocumentExtractionResult:
        """Extract all pages of `pdf_path` into the shared normalized schema."""
        t0 = time.perf_counter()
        pages_out: list[ExtractedPage] = []
        failed_pages: list[int] = []
        source_page_count = int(expected_source_page_count) if expected_source_page_count else 0

        requested_langs = [
            part.strip() for part in self.requested_ocr_languages.split("+") if part.strip()
        ]
        ocr_check = check_ocr_prerequisites(self._tess_info, required_languages=requested_langs)
        if strict_ocr_prereq and not ocr_check["ready"]:
            if source_page_count <= 0:
                try:
                    import pymupdf as fitz

                    with fitz.open(pdf_path) as probe:
                        source_page_count = int(probe.page_count)
                except Exception:
                    pass
            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="pymupdf_tesseract",
                source_page_count=source_page_count,
                failed_pages=(
                    list(range(1, source_page_count + 1)) if source_page_count > 0 else []
                ),
                error=f"{ocr_check['status']}: {'; '.join(ocr_check['issues'])}",
                conversion_seconds=0.0,
                extra_metadata={**self.metadata, "ocr_prerequisites": ocr_check},
            )

        import pymupdf as fitz

        try:
            with fitz.open(pdf_path) as doc:
                source_page_count = int(doc.page_count)
                for zero_idx in range(source_page_count):
                    page_num = zero_idx + 1
                    try:
                        page = doc.load_page(zero_idx)
                        warnings: list[str] = []
                        image_infos = page.get_image_info(xrefs=True) or []
                        native_dict = page.get_text("dict")
                        native_blocks = [
                            b for b in native_dict.get("blocks", []) if b.get("type") == 0
                        ]
                        needs_ocr, source_label = _should_route_page_to_ocr(
                            native_blocks,
                            len(image_infos),
                        )

                        ocr_used = False
                        blocks_dict = native_blocks
                        if needs_ocr:
                            if self.active_ocr_languages:
                                tp = page.get_textpage_ocr(
                                    language=self.active_ocr_languages,
                                    dpi=self.ocr_dpi,
                                    full=True,
                                )
                                ocr_dict = page.get_text("dict", textpage=tp)
                                blocks_dict = [
                                    b for b in ocr_dict.get("blocks", []) if b.get("type") == 0
                                ]
                                ocr_used = True
                                if self.active_ocr_languages != self.requested_ocr_languages:
                                    warnings.append(
                                        f"Requested OCR '{self.requested_ocr_languages}' "
                                        f"degraded to installed '{self.active_ocr_languages}'."
                                    )
                            else:
                                warnings.append(
                                    "OCR needed but Tesseract traineddata missing; native fallback."
                                )

                        # Sort deterministically top-to-bottom, left-to-right.
                        sorted_blocks = sorted(
                            blocks_dict,
                            key=lambda b: (
                                round(float(b["bbox"][1]), 1),
                                round(float(b["bbox"][0]), 1),
                            ),
                        )
                        norm_blocks: list[TextBlock] = []
                        for blk_idx, b in enumerate(sorted_blocks):
                            txt = _extract_block_text(b)
                            if not txt.strip():
                                continue
                            raw_bb = b.get("bbox")
                            bbox = (
                                BoundingBox(raw_bb[0], raw_bb[1], raw_bb[2], raw_bb[3])
                                if raw_bb and len(raw_bb) == 4
                                else None
                            )
                            norm_blocks.append(
                                TextBlock(
                                    block_id=f"{doc_id}-p{page_num}-b{blk_idx}",
                                    page_number=page_num,
                                    order_index=len(norm_blocks),
                                    block_type="paragraph",
                                    text=txt,
                                    bbox=bbox,
                                )
                            )

                        tables = _extract_tables_from_page(page, doc_id=doc_id, page_num=page_num)
                        figures: list[ExtractedFigure] = []
                        for fig_idx, img in enumerate(image_infos):
                            raw_bb = img.get("bbox")
                            bbox = (
                                BoundingBox(raw_bb[0], raw_bb[1], raw_bb[2], raw_bb[3])
                                if raw_bb and len(raw_bb) == 4
                                else None
                            )
                            figures.append(
                                ExtractedFigure(
                                    figure_id=f"{doc_id}-p{page_num}-f{fig_idx}",
                                    page_number=page_num,
                                    order_index=fig_idx,
                                    image_ref=f"xref:{img.get('xref', fig_idx)}",
                                    bbox=bbox,
                                )
                            )

                        pages_out.append(
                            ExtractedPage(
                                page_number=page_num,
                                text_source=source_label,
                                blocks=norm_blocks,
                                tables=tables,
                                figures=figures,
                                ocr_used=ocr_used,
                                warnings=warnings,
                            )
                        )
                    except Exception as page_exc:
                        failed_pages.append(page_num)
                        pages_out.append(
                            ExtractedPage(
                                page_number=page_num,
                                text_source="failed",
                                warnings=[f"Page extraction error: {type(page_exc).__name__}"],
                            )
                        )
        except Exception as exc:
            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="pymupdf_tesseract",
                source_page_count=source_page_count,
                pages=pages_out,
                failed_pages=failed_pages,
                error=f"{type(exc).__name__}: {exc}",
                conversion_seconds=time.perf_counter() - t0,
                extra_metadata=dict(self.metadata),
            )

        return DocumentExtractionResult(
            doc_id=doc_id,
            backend="pymupdf_tesseract",
            source_page_count=source_page_count,
            pages=pages_out,
            failed_pages=failed_pages,
            conversion_seconds=time.perf_counter() - t0,
            extra_metadata=dict(self.metadata),
        )
