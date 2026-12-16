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
from scripts.benchmarks.pdf_extraction.environment import inspect_tesseract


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


def _page_from_prov(prov_list: list[Any]) -> int:
    if not prov_list:
        return 1
    return int(getattr(prov_list[0], "page_no", 1) or 1)


class DoclingBenchmarkAdapter:
    """Offline benchmark adapter running Docling standard PDF pipeline strictly on CPU."""

    def __init__(
        self,
        *,
        cpu_threads: int = 4,
        ocr_engine: str = "auto",
        ocr_languages: str = "deu+eng",
        artifacts_path: Path | None = None,
    ) -> None:
        self.cpu_threads = cpu_threads
        self.requested_ocr_engine = ocr_engine
        self.requested_ocr_languages = ocr_languages
        self.artifacts_path = artifacts_path
        self._converter: Any = None
        self._tess_info = inspect_tesseract()
        self.metadata: dict[str, Any] = {}

    def initialize(self) -> float:
        """Instantiate Docling PDF pipeline on CPU and return initialization time."""
        # Force CPU-only visibility so CUDA is never implicitly initialized on 2 GB MX330.
        os.environ["CUDA_VISIBLE_DEVICES"] = ""

        t0 = time.perf_counter()
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            RapidOcrOptions,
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
        available_tess_langs = [
            lang for lang in requested_langs if lang in set(self._tess_info.languages)
        ]

        if self.requested_ocr_engine == "tesseract_cli" or (
            self.requested_ocr_engine == "auto" and self._tess_info.found and available_tess_langs
        ):
            pipeline_opts.ocr_options = TesseractCliOcrOptions(
                lang=available_tess_langs or ["eng"],
                tesseract_cmd=self._tess_info.executable or "tesseract",
            )
            active_ocr_engine = "tesseract_cli"
            active_ocr_langs = "+".join(available_tess_langs or ["eng"])
        else:
            pipeline_opts.ocr_options = RapidOcrOptions()
            active_ocr_engine = "rapidocr"
            active_ocr_langs = "rapidocr_default"

        converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_opts)}
        )
        # Warm pipeline model loading so cold init vs warm conversion can be timed distinctly.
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
        }
        return init_s

    def convert_document(self, *, doc_id: str, pdf_path: Path) -> DocumentExtractionResult:
        """Convert one PDF with initialized Docling converter and normalize results."""
        if self._converter is None:
            raise RuntimeError("DoclingBenchmarkAdapter.initialize() must be called first.")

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
                    source_page_count=len(getattr(conv_res, "pages", []) or []),
                    error="; ".join(err_msgs) or "Docling conversion failed.",
                    conversion_seconds=elapsed,
                    extra_metadata=dict(self.metadata),
                )

            doc = conv_res.document
            source_page_count = (
                int(doc.num_pages()) if callable(getattr(doc, "num_pages", None)) else 0
            )
            page_blocks: dict[int, list[TextBlock]] = defaultdict(list)
            page_tables: dict[int, list[ExtractedTable]] = defaultdict(list)
            page_figures: dict[int, list[ExtractedFigure]] = defaultdict(list)

            for item, _level in doc.iterate_items():
                prov = getattr(item, "prov", []) or []
                page_no = _page_from_prov(prov)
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

            pages_out: list[ExtractedPage] = []
            for p_no in range(1, source_page_count + 1):
                pages_out.append(
                    ExtractedPage(
                        page_number=p_no,
                        text_source="docling_pipeline",
                        blocks=page_blocks.get(p_no, []),
                        tables=page_tables.get(p_no, []),
                        figures=page_figures.get(p_no, []),
                        ocr_used=True,
                    )
                )

            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="docling_cpu",
                source_page_count=source_page_count,
                pages=pages_out,
                conversion_seconds=elapsed,
                extra_metadata=dict(self.metadata),
            )
        except Exception as exc:
            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="docling_cpu",
                source_page_count=0,
                error=f"{type(exc).__name__}: {exc}",
                conversion_seconds=time.perf_counter() - t0,
                extra_metadata=dict(self.metadata),
            )
