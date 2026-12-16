"""Docling CPU-only standard PDF pipeline benchmark adapter for Phase 1E-A."""

from __future__ import annotations

import importlib.metadata as md
import os
import time
from collections import defaultdict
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


def _independent_pdf_page_count(pdf_path: Path) -> int | None:
    """Independently read source PDF page count via pypdfium2 rather than Docling output."""
    try:
        import pypdfium2

        pdf = pypdfium2.PdfDocument(str(pdf_path))
        try:
            return int(len(pdf))
        finally:
            pdf.close()
    except Exception:
        return None


def _bbox_from_prov(prov_list: list[Any]) -> BoundingBox | None:
    if not prov_list:
        return None
    prov = prov_list[0]
    bbox = getattr(prov, "bbox", None)
    if bbox is None:
        return None
    return BoundingBox(
        x0=float(getattr(bbox, "l", 0.0)),
        y0=float(getattr(bbox, "t", 0.0)),
        x1=float(getattr(bbox, "r", 0.0)),
        y1=float(getattr(bbox, "b", 0.0)),
    )


def _extract_valid_page_no(
    prov_list: list[Any],
    *,
    source_page_count: int,
) -> tuple[int | None, str | None]:
    """Validate provenance exists and maps inside `[1, source_page_count]`; never default to 1."""
    if not prov_list:
        return None, "missing_provenance"
    raw_page_no = getattr(prov_list[0], "page_no", None)
    if raw_page_no is None or isinstance(raw_page_no, bool):
        return None, "missing_provenance"
    try:
        page_no = int(raw_page_no)
    except (TypeError, ValueError):
        return None, "missing_provenance"
    if page_no < 1 or (source_page_count > 0 and page_no > source_page_count):
        return None, "out_of_range_page"
    return page_no, None


def _normalize_conv_pages_map(raw_pages: SequenceLike[Any]) -> dict[int, Any]:
    """Normalize Docling `ConversionResult.pages` onto 1-based page numbers cleanly."""
    pages_list = list(raw_pages or [])
    if not pages_list:
        return {}
    raw_nos = [getattr(p, "page_no", None) for p in pages_list]
    valid_ints = [int(n) for n in raw_nos if isinstance(n, int) and not isinstance(n, bool)]
    zero_based = bool(valid_ints) and min(valid_ints) == 0
    mapping: dict[int, Any] = {}
    for p in pages_list:
        pno = getattr(p, "page_no", None)
        if not isinstance(pno, int) or isinstance(pno, bool):
            continue
        one_based = (pno + 1) if zero_based else pno
        if one_based >= 1:
            mapping[one_based] = p
    return mapping


def _infer_page_ocr_used(conv_page: Any) -> bool | None:
    """Derive per-page OCR attribution from Docling TextCell `from_ocr` flags, or None."""
    if conv_page is None:
        return None
    parsed = getattr(conv_page, "parsed_page", None)
    if parsed is None:
        return None
    ocr_flags: list[bool] = []
    for attr in ("textline_cells", "word_cells", "char_cells"):
        cells = getattr(parsed, attr, None)
        if not cells:
            continue
        for cell in cells:
            flag = getattr(cell, "from_ocr", None)
            if isinstance(flag, bool):
                ocr_flags.append(flag)
    if not ocr_flags:
        return None
    return any(ocr_flags)


def _is_conv_page_failed(conv_page: Any) -> bool:
    if conv_page is None:
        return False
    is_valid = getattr(conv_page, "is_valid", None)
    if is_valid is False:
        return True
    errors = getattr(conv_page, "errors", None)
    if errors:
        return True
    return False


SequenceLike = list | tuple


class DoclingBenchmarkAdapter:
    """Offline benchmark adapter running Docling standard PDF pipeline strictly on CPU."""

    def __init__(
        self,
        *,
        cpu_threads: int = 4,
        ocr_engine: str = "tesseract_cli",
        ocr_languages: str = "deu+eng",
        artifacts_path: Path | None = None,
    ) -> None:
        if ocr_engine != "tesseract_cli":
            raise ValueError(
                "DoclingBenchmarkAdapter requires ocr_engine='tesseract_cli' "
                "for baseline comparability."
            )
        self.cpu_threads = cpu_threads
        self.requested_ocr_engine = ocr_engine
        self.requested_ocr_languages = ocr_languages
        self.artifacts_path = artifacts_path
        self._converter: Any = None
        self._tess_info = inspect_tesseract()
        self.metadata: dict[str, Any] = {}

    def initialize(self) -> float:
        """Instantiate Docling PDF pipeline on CPU and return initialization time."""
        os.environ["CUDA_VISIBLE_DEVICES"] = ""

        t0 = time.perf_counter()
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            TesseractCliOcrOptions,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption

        pipeline_opts = PdfPipelineOptions()
        pipeline_opts.do_ocr = True
        pipeline_opts.do_table_structure = True
        pipeline_opts.generate_page_images = False
        pipeline_opts.generate_picture_images = False
        pipeline_opts.accelerator_options = AcceleratorOptions(
            num_threads=self.cpu_threads,
            device=AcceleratorDevice.CPU,
        )
        if self.artifacts_path is not None:
            pipeline_opts.artifacts_path = self.artifacts_path

        requested_langs = [
            part.strip() for part in self.requested_ocr_languages.split("+") if part.strip()
        ]
        ocr_check = check_ocr_prerequisites(self._tess_info, required_languages=requested_langs)
        available_tess_langs = [
            lang for lang in requested_langs if lang in set(self._tess_info.languages)
        ]

        pipeline_opts.ocr_options = TesseractCliOcrOptions(
            lang=available_tess_langs or ["eng"],
            tesseract_cmd=self._tess_info.executable or "tesseract",
        )
        active_ocr_engine = "tesseract_cli"
        active_ocr_langs = "+".join(available_tess_langs) if ocr_check["ready"] else None

        converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_opts)}
        )
        converter.initialize_pipeline(InputFormat.PDF)
        init_s = time.perf_counter() - t0
        self._converter = converter

        try:
            docling_ver = md.version("docling")
        except md.PackageNotFoundError:
            docling_ver = "unknown"

        self.metadata = {
            "backend": "docling_cpu",
            "docling_version": docling_ver,
            "device": "cpu",
            "cpu_threads": self.cpu_threads,
            "do_ocr": True,
            "do_table_structure": True,
            "do_layout_analysis": True,
            "vlm_enabled": False,
            "requested_ocr_engine": self.requested_ocr_engine,
            "active_ocr_engine": active_ocr_engine,
            "requested_ocr_languages": self.requested_ocr_languages,
            "active_ocr_languages": active_ocr_langs,
            "ocr_prerequisites": ocr_check,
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
        """Convert one PDF with initialized Docling converter using verified source page count."""
        if self._converter is None:
            raise RuntimeError("DoclingBenchmarkAdapter.initialize() must be called first.")

        indep_pages = _independent_pdf_page_count(pdf_path)
        if expected_source_page_count is not None and expected_source_page_count > 0:
            authoritative_pages = int(expected_source_page_count)
        elif indep_pages is not None and indep_pages > 0:
            authoritative_pages = indep_pages
        else:
            authoritative_pages = 0

        requested_langs = [
            part.strip() for part in self.requested_ocr_languages.split("+") if part.strip()
        ]
        ocr_check = check_ocr_prerequisites(self._tess_info, required_languages=requested_langs)
        if strict_ocr_prereq and not ocr_check["ready"]:
            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="docling_cpu",
                source_page_count=authoritative_pages,
                failed_pages=(
                    list(range(1, authoritative_pages + 1)) if authoritative_pages > 0 else []
                ),
                error=f"{ocr_check['status']}: {'; '.join(ocr_check['issues'])}",
                conversion_seconds=0.0,
                extra_metadata={**self.metadata, "ocr_prerequisites": ocr_check},
            )

        from docling.datamodel.base_models import ConversionStatus
        from docling_core.types.doc import PictureItem, SectionHeaderItem, TableItem, TextItem

        t0 = time.perf_counter()
        try:
            conv_res = self._converter.convert(str(pdf_path), raises_on_error=False)
            elapsed = time.perf_counter() - t0

            if conv_res.status == ConversionStatus.FAILURE:
                err_msgs = [str(e.error_message) for e in getattr(conv_res, "errors", [])]
                return DocumentExtractionResult(
                    doc_id=doc_id,
                    backend="docling_cpu",
                    source_page_count=authoritative_pages,
                    failed_pages=(
                        list(range(1, authoritative_pages + 1)) if authoritative_pages > 0 else []
                    ),
                    error="; ".join(err_msgs) or "Docling conversion failed.",
                    conversion_seconds=elapsed,
                    extra_metadata=dict(self.metadata),
                )

            doc = conv_res.document
            docling_reported_pages = (
                int(doc.num_pages()) if callable(getattr(doc, "num_pages", None)) else 0
            )
            if authoritative_pages <= 0:
                authoritative_pages = docling_reported_pages

            conv_pages_map = _normalize_conv_pages_map(getattr(conv_res, "pages", []))
            doc_pages_keys = {
                int(k)
                for k in (getattr(doc, "pages", {}) or {}).keys()
                if isinstance(k, int) and not isinstance(k, bool) and 1 <= k <= authoritative_pages
            }

            page_blocks: dict[int, list[TextBlock]] = defaultdict(list)
            page_tables: dict[int, list[ExtractedTable]] = defaultdict(list)
            page_figures: dict[int, list[ExtractedFigure]] = defaultdict(list)
            missing_prov_items = 0
            out_of_range_items = 0

            for item, _level in doc.iterate_items():
                prov = getattr(item, "prov", []) or []
                page_no, prov_err = _extract_valid_page_no(
                    prov, source_page_count=authoritative_pages
                )
                if page_no is None:
                    if prov_err == "missing_provenance":
                        missing_prov_items += 1
                    else:
                        out_of_range_items += 1
                    continue
                bbox = _bbox_from_prov(prov)

                if isinstance(item, TableItem):
                    t_data = getattr(item, "data", None)
                    raw_cells = getattr(t_data, "table_cells", []) if t_data is not None else []
                    num_rows = int(getattr(t_data, "num_rows", 0) if t_data is not None else 0)
                    num_cols = int(getattr(t_data, "num_cols", 0) if t_data is not None else 0)
                    norm_cells = [
                        TableCell(
                            row=int(c.start_row_offset_idx),
                            col=int(c.start_col_offset_idx),
                            text=str(c.text),
                            row_span=max(1, int(c.row_span)),
                            col_span=max(1, int(c.col_span)),
                            is_header=bool(
                                getattr(c, "column_header", False)
                                or getattr(c, "row_header", False)
                            ),
                        )
                        for c in raw_cells
                    ]
                    tbl_idx = len(page_tables[page_no])
                    page_tables[page_no].append(
                        ExtractedTable(
                            table_id=f"{doc_id}-p{page_no}-t{tbl_idx}",
                            page_number=page_no,
                            order_index=tbl_idx,
                            num_rows=num_rows,
                            num_cols=num_cols,
                            cells=norm_cells,
                            bbox=bbox,
                        )
                    )
                elif isinstance(item, PictureItem):
                    fig_idx = len(page_figures[page_no])
                    caption = (
                        item.caption_text(doc)
                        if callable(getattr(item, "caption_text", None))
                        else None
                    )
                    page_figures[page_no].append(
                        ExtractedFigure(
                            figure_id=f"{doc_id}-p{page_no}-f{fig_idx}",
                            page_number=page_no,
                            order_index=fig_idx,
                            caption=caption,
                            bbox=bbox,
                        )
                    )
                elif isinstance(item, (SectionHeaderItem, TextItem)):
                    text_val = str(getattr(item, "text", ""))
                    if not text_val.strip():
                        continue
                    blk_idx = len(page_blocks[page_no])
                    is_heading = isinstance(item, SectionHeaderItem)
                    label_str = str(getattr(item, "label", "paragraph"))
                    page_blocks[page_no].append(
                        TextBlock(
                            block_id=f"{doc_id}-p{page_no}-b{blk_idx}",
                            page_number=page_no,
                            order_index=blk_idx,
                            block_type="heading" if is_heading else label_str.lower(),
                            text=text_val,
                            bbox=bbox,
                            heading_level=getattr(item, "level", None) if is_heading else None,
                        )
                    )

            failed_pages: list[int] = []
            for p_no in range(1, authoritative_pages + 1):
                c_page = conv_pages_map.get(p_no)
                if _is_conv_page_failed(c_page):
                    failed_pages.append(p_no)

            if conv_pages_map:
                covered_pages = {
                    p_no
                    for p_no in conv_pages_map
                    if 1 <= p_no <= authoritative_pages and p_no not in failed_pages
                }
            elif doc_pages_keys:
                covered_pages = {p_no for p_no in doc_pages_keys if p_no not in failed_pages}
            else:
                covered_pages = set()

            partial_status_error: str | None = None
            is_partial = conv_res.status == ConversionStatus.PARTIAL_SUCCESS
            if is_partial and len(covered_pages) == authoritative_pages and not failed_pages:
                # Never allow partial status to silently claim 100% valid coverage.
                err_msgs = [str(e.error_message) for e in getattr(conv_res, "errors", [])]
                partial_status_error = "; ".join(err_msgs) or "Docling returned PARTIAL_SUCCESS."

            pages_out: list[ExtractedPage] = []
            for p_no in sorted(covered_pages):
                page_warnings: list[str] = []
                ocr_used = _infer_page_ocr_used(conv_pages_map.get(p_no))
                if missing_prov_items > 0 and p_no == sorted(covered_pages)[0]:
                    page_warnings.append(
                        f"Ignored {missing_prov_items} item(s) missing page provenance."
                    )
                if out_of_range_items > 0 and p_no == sorted(covered_pages)[0]:
                    page_warnings.append(
                        f"Ignored {out_of_range_items} item(s) outside source page range."
                    )
                pages_out.append(
                    ExtractedPage(
                        page_number=p_no,
                        text_source="docling_pipeline",
                        blocks=page_blocks.get(p_no, []),
                        tables=page_tables.get(p_no, []),
                        figures=page_figures.get(p_no, []),
                        ocr_used=ocr_used,
                        warnings=page_warnings,
                    )
                )

            extra_meta = {
                **self.metadata,
                "docling_reported_pages": docling_reported_pages,
                "conversion_status": str(conv_res.status),
                "missing_provenance_items": missing_prov_items,
                "out_of_range_provenance_items": out_of_range_items,
            }

            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="docling_cpu",
                source_page_count=authoritative_pages,
                pages=pages_out,
                failed_pages=sorted(set(failed_pages)),
                error=partial_status_error,
                conversion_seconds=elapsed,
                extra_metadata=extra_meta,
            )
        except Exception as exc:
            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="docling_cpu",
                source_page_count=authoritative_pages,
                failed_pages=(
                    list(range(1, authoritative_pages + 1)) if authoritative_pages > 0 else []
                ),
                error=f"{type(exc).__name__}: {exc}",
                conversion_seconds=time.perf_counter() - t0,
                extra_metadata=dict(self.metadata),
            )
