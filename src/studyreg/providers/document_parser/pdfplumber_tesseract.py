"""Production-ready lightweight PDF + Tesseract OCR parser using pdfplumber and pypdfium2."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path
from typing import Any, Literal

import pdfplumber
import pypdfium2 as pdfium
import pytesseract
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils.exceptions import PdfminerException
from pytesseract import Output, TesseractNotFoundError

from studyreg.providers.document_parser.exceptions import (
    CorruptedPDFError,
    EmptyDocumentError,
    PasswordProtectedPDFError,
    UnsupportedFileError,
)
from studyreg.providers.document_parser.schemas import (
    BoundingBox,
    ContentBlock,
    ContentBlockType,
    DiagnosticCode,
    DocumentExtractionResult,
    ExtractedPage,
    ExtractedTable,
    ExtractionConfiguration,
    ExtractionDiagnostic,
    ExtractionDocumentStatus,
    ExtractionIssue,
    ExtractionMetadata,
    ExtractionMethod,
    OCRExtractionMetadata,
    PageExtractionStatus,
    ParserCapabilities,
    ParserExtractionMetadata,
    PDFExtractionMetadata,
    TableCell,
    validate_document_extraction_result,
)

_LANG_TO_TESSERACT: dict[str, str] = {
    "de": "deu",
    "en": "eng",
}

_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"§\s*\d+[A-Za-z]?"
    r"|Teil\s+[IVXLCDM\d]+"
    r"|Kapitel\s+\d+"
    r"|Abschnitt\s+\d+"
    r"|Anlage\s+[A-Z\d]+"
    r"|Modul\s+[A-Za-z0-9.-]+"
    r"|Artikel\s+\d+"
    r"|Section\s+\d+(?:\.\d+)*"
    r"|Chapter\s+\d+"
    r"|Article\s+\d+"
    r"|Appendix\s+[A-Z\d]+"
    r"|Part\s+[IVXLCDM\d]+"
    r")\b",
    re.IGNORECASE,
)
_LIST_ITEM_RE = re.compile(r"^\s*(?:[•\-\*–]|\d+[.)]|\([a-zA-Z0-9]+\)|[a-z]\))\s+")

_DEFAULT_WINDOWS_TESSERACT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")


def _resolve_tesseract_cmd(explicit_cmd: str | None) -> str | None:
    if explicit_cmd and explicit_cmd.strip():
        return explicit_cmd.strip()
    on_path = shutil.which("tesseract")
    if on_path:
        return on_path
    if os.name == "nt" and _DEFAULT_WINDOWS_TESSERACT.is_file():
        return str(_DEFAULT_WINDOWS_TESSERACT)
    return None


def _clamp_bbox(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    width: float,
    height: float,
) -> BoundingBox:
    cx0 = max(0.0, min(float(x0), width))
    cy0 = max(0.0, min(float(y0), height))
    cx1 = max(cx0, min(float(x1), width))
    cy1 = max(cy0, min(float(y1), height))
    return BoundingBox(x0=cx0, y0=cy0, x1=cx1, y1=cy1)


def _normalize_rotation(raw_rotation: object) -> int:
    try:
        deg = int(raw_rotation or 0) % 360
    except (TypeError, ValueError):
        return 0
    return deg if deg in (0, 90, 180, 270) else 0


def _compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _classify_block_type(
    text: str,
    *,
    page_number: int,
    block_index: int,
    avg_font_size: float | None,
    median_font_size: float | None,
    is_bold: bool,
) -> tuple[ContentBlockType, int | None]:
    stripped = text.strip()
    if _HEADING_RE.match(stripped):
        level = 2
        if re.match(r"^\s*(?:Teil|Kapitel|Chapter|Part|Anlage|Appendix)\b", stripped, re.I):
            level = 1
        elif re.match(r"^\s*§\s*\d+", stripped):
            level = 2
        return ContentBlockType.HEADING, level

    if (
        len(stripped) <= 120
        and "\n" not in stripped
        and (
            (
                avg_font_size is not None
                and median_font_size is not None
                and avg_font_size >= median_font_size * 1.2
            )
            or (is_bold and len(stripped.split()) <= 12)
        )
    ):
        if page_number == 1 and block_index == 0:
            return ContentBlockType.TITLE, 1
        return ContentBlockType.HEADING, 2

    if _LIST_ITEM_RE.match(stripped):
        return ContentBlockType.LIST_ITEM, None

    return ContentBlockType.PARAGRAPH, None


def _table_markdown(grid: list[list[str]]) -> str:
    if not grid:
        return ""
    col_count = max(len(row) for row in grid)
    if col_count == 0:
        return ""
    normalized = [row + [""] * (col_count - len(row)) for row in grid]
    widths = [max(1, *(len(row[col]) for row in normalized)) for col in range(col_count)]
    lines: list[str] = []
    for row_idx, row in enumerate(normalized):
        lines.append(
            "| " + " | ".join(cell.ljust(widths[col]) for col, cell in enumerate(row)) + " |"
        )
        if row_idx == 0:
            lines.append("| " + " | ".join("-" * widths[col] for col in range(col_count)) + " |")
    return "\n".join(lines)


class PdfPlumberTesseractParser:
    """Lightweight CPU-first PDF parser using pdfplumber, pypdfium2, and Tesseract OCR."""

    def __init__(
        self,
        *,
        tesseract_cmd: str | None = None,
        ocr_dpi: int = 300,
        min_native_chars: int = 50,
    ) -> None:
        if ocr_dpi < 72 or ocr_dpi > 600:
            raise ValueError("ocr_dpi must be between 72 and 600.")
        if min_native_chars < 0:
            raise ValueError("min_native_chars must be non-negative.")
        self._tesseract_cmd = _resolve_tesseract_cmd(tesseract_cmd)
        self._ocr_dpi = ocr_dpi
        self._min_native_chars = min_native_chars

    @property
    def provider_name(self) -> str:
        return "pdfplumber_tesseract"

    @property
    def provider_version(self) -> str:
        return "1.0.0"

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(
            digital_text=True,
            ocr=self._tesseract_cmd is not None,
            mixed_text_image=True,
            reading_order=True,
            structured_tables=True,
            figure_metadata=False,
        )

    def _run_ocr_on_page(
        self,
        pdf_doc: pdfium.PdfDocument,
        *,
        page_index: int,
        page_width: float,
        page_height: float,
        languages: tuple[Literal["de", "en"], ...],
    ) -> tuple[list[tuple[float, float, float, float, str]], float | None, str | None]:
        if self._tesseract_cmd is None:
            return [], None, "Tesseract executable not found."
        pytesseract.pytesseract.tesseract_cmd = self._tesseract_cmd

        pdf_page = pdf_doc[page_index]
        scale = float(self._ocr_dpi) / 72.0
        bitmap = pdf_page.render(scale=scale)
        pil_image = bitmap.to_pil()
        tess_langs = (
            "+".join(_LANG_TO_TESSERACT.get(lang, "eng") for lang in languages) or "deu+eng"
        )
        try:
            data: dict[str, list[Any]] = pytesseract.image_to_data(
                pil_image,
                lang=tess_langs,
                output_type=Output.DICT,
            )
        except TesseractNotFoundError:
            return [], None, "Tesseract executable not found."
        except Exception as exc:  # noqa: BLE001
            return [], None, f"OCR failed: {type(exc).__name__}"
        finally:
            pil_image.close()

        lines_by_key: dict[tuple[int, int, int], list[tuple[float, float, float, float, str]]] = {}
        confs: list[float] = []
        n_boxes = len(data.get("text", []))
        inv_scale = 72.0 / float(self._ocr_dpi)
        for i in range(n_boxes):
            raw_text = str(data["text"][i] or "").strip()
            if not raw_text:
                continue
            try:
                conf_val = float(data["conf"][i])
            except (TypeError, ValueError):
                conf_val = -1.0
            if conf_val >= 0.0:
                confs.append(min(1.0, max(0.0, conf_val / 100.0)))
            x0 = float(data["left"][i]) * inv_scale
            y0 = float(data["top"][i]) * inv_scale
            x1 = x0 + float(data["width"][i]) * inv_scale
            y1 = y0 + float(data["height"][i]) * inv_scale
            key = (
                int(data.get("block_num", [0])[i]),
                int(data.get("par_num", [0])[i]),
                int(data.get("line_num", [0])[i]),
            )
            lines_by_key.setdefault(key, []).append(
                (
                    max(0.0, min(x0, page_width)),
                    max(0.0, min(y0, page_height)),
                    max(0.0, min(x1, page_width)),
                    max(0.0, min(y1, page_height)),
                    raw_text,
                )
            )

        line_items: list[tuple[float, float, float, float, str]] = []
        for words in lines_by_key.values():
            words_sorted = sorted(words, key=lambda w: w[0])
            text = " ".join(w[4] for w in words_sorted).strip()
            if not text:
                continue
            lx0 = min(w[0] for w in words_sorted)
            ly0 = min(w[1] for w in words_sorted)
            lx1 = max(w[2] for w in words_sorted)
            ly1 = max(w[3] for w in words_sorted)
            line_items.append((lx0, ly0, lx1, ly1, text))

        mean_conf = (sum(confs) / len(confs)) if confs else None
        return line_items, mean_conf, None

    def extract(
        self,
        source_path: Path,
        extraction_configuration: ExtractionConfiguration,
    ) -> DocumentExtractionResult:
        if not source_path.exists() or not source_path.is_file():
            raise UnsupportedFileError(
                "Source PDF path does not exist.",
                provider=self.provider_name,
                error_code="UNSUPPORTED_FILE",
            )
        if source_path.suffix.lower() != ".pdf":
            raise UnsupportedFileError(
                "Source file must have a .pdf extension.",
                provider=self.provider_name,
                error_code="UNSUPPORTED_FILE",
            )

        source_sha256 = _compute_sha256(source_path)

        try:
            pdf_handle = pdfplumber.open(source_path)
        except PDFPasswordIncorrect as exc:
            raise PasswordProtectedPDFError(
                "PDF document is password-protected.",
                provider=self.provider_name,
                error_code="PASSWORD_PROTECTED_PDF",
            ) from exc
        except PdfminerException as exc:
            if isinstance(exc.__cause__, PDFPasswordIncorrect):
                raise PasswordProtectedPDFError(
                    "PDF document is password-protected.",
                    provider=self.provider_name,
                    error_code="PASSWORD_PROTECTED_PDF",
                ) from exc
            raise CorruptedPDFError(
                f"Unable to open PDF document: {type(exc).__name__}",
                provider=self.provider_name,
                error_code="CORRUPTED_PDF",
            ) from exc
        except (PDFSyntaxError, OSError, ValueError) as exc:
            raise CorruptedPDFError(
                f"Unable to open PDF document: {type(exc).__name__}",
                provider=self.provider_name,
                error_code="CORRUPTED_PDF",
            ) from exc

        try:
            with pdf_handle as pdf:
                total_pages = len(pdf.pages)
                if total_pages == 0:
                    raise EmptyDocumentError(
                        "PDF document contains zero pages.",
                        provider=self.provider_name,
                        error_code="EMPTY_DOCUMENT",
                    )

                pdfium_doc: pdfium.PdfDocument | None = None
                try:
                    pdfium_doc = pdfium.PdfDocument(str(source_path))
                except Exception:  # noqa: BLE001
                    pdfium_doc = None

                extracted_pages: list[ExtractedPage] = []
                doc_warnings: list[ExtractionIssue] = []
                doc_diagnostics: list[ExtractionDiagnostic] = []
                any_ocr_used = False
                ocr_confidences: list[float] = []
                raw_title = (
                    str(pdf.metadata.get("Title")).strip()
                    if isinstance(pdf.metadata, dict) and pdf.metadata.get("Title")
                    else None
                )

                try:
                    for page_idx, page in enumerate(pdf.pages):
                        page_number = page_idx + 1
                        width_pts = max(1.0, float(page.width))
                        height_pts = max(1.0, float(page.height))
                        rotation = _normalize_rotation(getattr(page, "rotation", 0))
                        page_warnings: list[ExtractionIssue] = []

                        # 1. Extract tables via pdfplumber
                        raw_tables = page.find_tables() or []
                        table_bboxes: list[tuple[float, float, float, float]] = []
                        extracted_tables: list[ExtractedTable] = []
                        pending_items: list[tuple[float, float, str, Any]] = []

                        for t_idx, raw_table in enumerate(raw_tables):
                            tx0, ty0, tx1, ty1 = raw_table.bbox
                            table_bboxes.append((tx0, ty0, tx1, ty1))
                            raw_rows = raw_table.extract() or []
                            cleaned_rows = [
                                [str(cell).strip() if cell is not None else "" for cell in row]
                                for row in raw_rows
                                if any(cell is not None and str(cell).strip() for cell in row)
                            ]
                            if not cleaned_rows:
                                continue
                            row_count = len(cleaned_rows)
                            col_count = max(len(r) for r in cleaned_rows)
                            cells: list[TableCell] = []
                            for r_i, row in enumerate(cleaned_rows):
                                for c_i in range(col_count):
                                    val = row[c_i] if c_i < len(row) else ""
                                    cells.append(
                                        TableCell(
                                            row=r_i,
                                            column=c_i,
                                            text=val,
                                            is_header=(r_i == 0),
                                        )
                                    )
                            table_id = f"p{page_number}_t{t_idx}"
                            bbox = _clamp_bbox(
                                tx0, ty0, tx1, ty1, width=width_pts, height=height_pts
                            )
                            pending_items.append(
                                (
                                    bbox.y0,
                                    bbox.x0,
                                    "table",
                                    (
                                        table_id,
                                        bbox,
                                        row_count,
                                        col_count,
                                        tuple(cells),
                                        _table_markdown(cleaned_rows),
                                    ),
                                )
                            )

                        # 2. Extract native text outside table bounding boxes
                        words = (
                            page.extract_words(
                                keep_blank_chars=False,
                                use_text_flow=True,
                                extra_attrs=["size", "fontname"],
                            )
                            or []
                        )
                        non_table_words: list[dict[str, Any]] = []
                        for w in words:
                            cx = (float(w["x0"]) + float(w["x1"])) / 2.0
                            cy = (float(w["top"]) + float(w["bottom"])) / 2.0
                            in_table = any(
                                tb[0] <= cx <= tb[2] and tb[1] <= cy <= tb[3] for tb in table_bboxes
                            )
                            if not in_table:
                                non_table_words.append(w)

                        native_char_count = sum(
                            len(str(w.get("text", "")).strip()) for w in non_table_words
                        )
                        font_sizes = [
                            float(w["size"])
                            for w in non_table_words
                            if isinstance(w.get("size"), (int, float))
                        ]
                        median_font = (
                            sorted(font_sizes)[len(font_sizes) // 2] if font_sizes else None
                        )

                        # Group native words into visual lines
                        lines: list[dict[str, Any]] = []
                        for w in sorted(
                            non_table_words,
                            key=lambda item: (round(float(item["top"]), 1), float(item["x0"])),
                        ):
                            top = float(w["top"])
                            if lines and abs(top - lines[-1]["top"]) <= 4.0:
                                lines[-1]["words"].append(w)
                                lines[-1]["x0"] = min(lines[-1]["x0"], float(w["x0"]))
                                lines[-1]["x1"] = max(lines[-1]["x1"], float(w["x1"]))
                                lines[-1]["bottom"] = max(lines[-1]["bottom"], float(w["bottom"]))
                            else:
                                lines.append(
                                    {
                                        "top": top,
                                        "bottom": float(w["bottom"]),
                                        "x0": float(w["x0"]),
                                        "x1": float(w["x1"]),
                                        "words": [w],
                                    }
                                )

                        # Group lines into semantic blocks (headings vs paragraphs)
                        native_blocks: list[dict[str, Any]] = []
                        for line in lines:
                            line_words = sorted(line["words"], key=lambda item: float(item["x0"]))
                            line_text = " ".join(
                                str(item["text"]).strip() for item in line_words
                            ).strip()
                            if not line_text:
                                continue
                            line_sizes = [
                                float(item["size"])
                                for item in line_words
                                if isinstance(item.get("size"), (int, float))
                            ]
                            avg_size = sum(line_sizes) / len(line_sizes) if line_sizes else None
                            is_bold = any(
                                "bold" in str(item.get("fontname", "")).lower()
                                for item in line_words
                            )
                            is_heading_line = bool(_HEADING_RE.match(line_text)) or bool(
                                _LIST_ITEM_RE.match(line_text)
                            )

                            if native_blocks:
                                prev = native_blocks[-1]
                                prev_height = max(8.0, prev["bottom"] - prev["top"])
                                gap = line["top"] - prev["bottom"]
                                if (
                                    not is_heading_line
                                    and not prev["is_heading_like"]
                                    and gap <= prev_height * 1.4
                                ):
                                    prev["text"] = f"{prev['text']}\n{line_text}"
                                    prev["bottom"] = max(prev["bottom"], line["bottom"])
                                    prev["x0"] = min(prev["x0"], line["x0"])
                                    prev["x1"] = max(prev["x1"], line["x1"])
                                    continue

                            native_blocks.append(
                                {
                                    "x0": line["x0"],
                                    "top": line["top"],
                                    "x1": line["x1"],
                                    "bottom": line["bottom"],
                                    "text": line_text,
                                    "avg_size": avg_size,
                                    "is_bold": is_bold,
                                    "is_heading_like": is_heading_line,
                                }
                            )

                        # 3. Decide whether OCR is needed for this page
                        ocr_mode = extraction_configuration.ocr_mode
                        needs_ocr = ocr_mode == "always" or (
                            ocr_mode == "auto"
                            and native_char_count < self._min_native_chars
                            and not extracted_tables
                            and not pending_items
                        )

                        ocr_used = False
                        ocr_conf: float | None = None
                        ocr_langs: tuple[Literal["de", "en"], ...] = ()

                        if needs_ocr and pdfium_doc is not None:
                            ocr_lines, ocr_conf, ocr_err = self._run_ocr_on_page(
                                pdfium_doc,
                                page_index=page_idx,
                                page_width=width_pts,
                                page_height=height_pts,
                                languages=extraction_configuration.languages,
                            )
                            if ocr_err is not None:
                                page_warnings.append(
                                    ExtractionIssue(
                                        code="OCR_WARNING",
                                        message=ocr_err,
                                        page_number=page_number,
                                    )
                                )
                            elif ocr_lines:
                                ocr_used = True
                                any_ocr_used = True
                                ocr_langs = extraction_configuration.languages
                                if ocr_conf is not None:
                                    ocr_confidences.append(ocr_conf)
                                for ox0, oy0, ox1, oy1, otext in ocr_lines:
                                    pending_items.append(
                                        (
                                            oy0,
                                            ox0,
                                            "ocr_block",
                                            (ox0, oy0, ox1, oy1, otext),
                                        )
                                    )

                        if not ocr_used:
                            for blk in native_blocks:
                                pending_items.append(
                                    (
                                        blk["top"],
                                        blk["x0"],
                                        "native_block",
                                        blk,
                                    )
                                )

                        # 4. Sort in reading order and assign unique reading_order_index
                        pending_items.sort(key=lambda item: (item[0], item[1]))
                        content_blocks: list[ContentBlock] = []
                        next_order = 0
                        block_counter = 0

                        for _, _, kind, payload in pending_items:
                            if kind == "table":
                                (
                                    table_id,
                                    tbbox,
                                    row_count,
                                    col_count,
                                    cells,
                                    markdown,
                                ) = payload
                                table_order = next_order
                                next_order += 1
                                extracted_tables.append(
                                    ExtractedTable(
                                        table_id=table_id,
                                        page_number=page_number,
                                        reading_order_index=table_order,
                                        bounding_box=tbbox,
                                        row_count=row_count,
                                        column_count=col_count,
                                        cells=cells,
                                        header_rows=(0,) if row_count >= 1 else (),
                                        markdown=markdown,
                                    )
                                )
                                ref_order = next_order
                                next_order += 1
                                content_blocks.append(
                                    ContentBlock(
                                        block_id=f"p{page_number}_b{block_counter}",
                                        block_type=ContentBlockType.TABLE_REFERENCE,
                                        text=f"Table {len(extracted_tables)}",
                                        reading_order_index=ref_order,
                                        page_number=page_number,
                                        bounding_box=tbbox,
                                        extraction_method=ExtractionMethod.NATIVE_TEXT,
                                        referenced_table_id=table_id,
                                    )
                                )
                                block_counter += 1
                            elif kind == "native_block":
                                blk = payload
                                btype, hlevel = _classify_block_type(
                                    blk["text"],
                                    page_number=page_number,
                                    block_index=block_counter,
                                    avg_font_size=blk["avg_size"],
                                    median_font_size=median_font,
                                    is_bold=blk["is_bold"],
                                )
                                content_blocks.append(
                                    ContentBlock(
                                        block_id=f"p{page_number}_b{block_counter}",
                                        block_type=btype,
                                        text=blk["text"],
                                        reading_order_index=next_order,
                                        page_number=page_number,
                                        bounding_box=_clamp_bbox(
                                            blk["x0"],
                                            blk["top"],
                                            blk["x1"],
                                            blk["bottom"],
                                            width=width_pts,
                                            height=height_pts,
                                        ),
                                        extraction_method=ExtractionMethod.NATIVE_TEXT,
                                        heading_level=hlevel,
                                    )
                                )
                                next_order += 1
                                block_counter += 1
                            elif kind == "ocr_block":
                                ox0, oy0, ox1, oy1, otext = payload
                                btype, hlevel = _classify_block_type(
                                    otext,
                                    page_number=page_number,
                                    block_index=block_counter,
                                    avg_font_size=None,
                                    median_font_size=None,
                                    is_bold=False,
                                )
                                content_blocks.append(
                                    ContentBlock(
                                        block_id=f"p{page_number}_b{block_counter}",
                                        block_type=btype,
                                        text=otext,
                                        reading_order_index=next_order,
                                        page_number=page_number,
                                        bounding_box=_clamp_bbox(
                                            ox0,
                                            oy0,
                                            ox1,
                                            oy1,
                                            width=width_pts,
                                            height=height_pts,
                                        ),
                                        extraction_method=ExtractionMethod.OCR,
                                        confidence=ocr_conf,
                                        heading_level=hlevel,
                                    )
                                )
                                next_order += 1
                                block_counter += 1

                        if page_warnings:
                            doc_warnings.extend(page_warnings)

                        extracted_pages.append(
                            ExtractedPage(
                                page_number=page_number,
                                width_points=width_pts,
                                height_points=height_pts,
                                rotation_degrees=rotation,
                                status=PageExtractionStatus.COMPLETED,
                                ocr_used=ocr_used,
                                ocr_confidence=ocr_conf,
                                ocr_languages=ocr_langs,
                                content_blocks=tuple(content_blocks),
                                tables=tuple(extracted_tables),
                                warnings=tuple(page_warnings),
                            )
                        )
                finally:
                    if pdfium_doc is not None:
                        pdfium_doc.close()

                mean_doc_ocr_conf = (
                    sum(ocr_confidences) / len(ocr_confidences) if ocr_confidences else None
                )
                if doc_warnings:
                    doc_diagnostics.append(
                        ExtractionDiagnostic(
                            code=DiagnosticCode.PARTIAL_EXTRACTION,
                            message="Document extracted with page-level warnings.",
                        )
                    )

                result = DocumentExtractionResult(
                    source_document_id=extraction_configuration.source_document_id,
                    source_document_version_id=(
                        extraction_configuration.source_document_version_id
                    ),
                    source_sha256=source_sha256,
                    parser_provider_name=self.provider_name,
                    parser_provider_version=self.provider_version,
                    extraction_configuration=extraction_configuration,
                    extraction_metadata=ExtractionMetadata(
                        pdf=PDFExtractionMetadata(
                            page_count=total_pages,
                            encrypted=False,
                            title=raw_title,
                        ),
                        ocr=OCRExtractionMetadata(
                            used=any_ocr_used,
                            engine_name="tesseract" if any_ocr_used else None,
                            languages=extraction_configuration.languages if any_ocr_used else (),
                            confidence=mean_doc_ocr_conf,
                        ),
                        parser=ParserExtractionMetadata(
                            name=self.provider_name,
                            version=self.provider_version,
                            capabilities=self.capabilities,
                        ),
                    ),
                    diagnostics=tuple(doc_diagnostics),
                    source_page_count=total_pages,
                    extracted_page_count=total_pages,
                    processing_status=ExtractionDocumentStatus.COMPLETED,
                    pages=tuple(extracted_pages),
                    warnings=tuple(doc_warnings),
                )
                return validate_document_extraction_result(
                    result,
                    expected_source_document_id=extraction_configuration.source_document_id,
                    expected_source_document_version_id=(
                        extraction_configuration.source_document_version_id
                    ),
                    expected_sha256=source_sha256,
                    expected_source_page_count=total_pages,
                )
        except (
            UnsupportedFileError,
            EmptyDocumentError,
            PasswordProtectedPDFError,
            CorruptedPDFError,
        ):
            raise
        except PDFPasswordIncorrect as exc:
            raise PasswordProtectedPDFError(
                "PDF document is password-protected.",
                provider=self.provider_name,
                error_code="PASSWORD_PROTECTED_PDF",
            ) from exc
        except (PDFSyntaxError, OSError, ValueError) as exc:
            raise CorruptedPDFError(
                f"Failed to parse PDF document: {type(exc).__name__}",
                provider=self.provider_name,
                error_code="CORRUPTED_PDF",
            ) from exc
