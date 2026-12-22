"""Deterministic reconstruction of normalized parser output into derived records."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from studyreg.providers.document_parser.schemas import (
    DocumentExtractionResult,
    ExtractedTable,
)


@dataclass(frozen=True, slots=True)
class ReconstructedSection:
    id: uuid.UUID
    key: str
    parent_key: str | None
    section_number: str | None
    heading: str
    section_path: str
    display_order: int
    page_number: int


@dataclass(frozen=True, slots=True)
class ReconstructedParagraph:
    id: uuid.UUID
    key: str
    page_number: int
    section_key: str | None
    paragraph_number: str | None
    display_order: int
    text: str
    bounding_box: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class ReconstructedTable:
    id: uuid.UUID
    key: str
    page_number: int
    section_key: str | None
    table_number: str | None
    caption: str | None
    structured_data: dict[str, object]
    markdown_text: str
    extraction_metadata: dict[str, object]


@dataclass(frozen=True, slots=True)
class ReconstructedDocument:
    sections: tuple[ReconstructedSection, ...]
    paragraphs: tuple[ReconstructedParagraph, ...]
    tables: tuple[ReconstructedTable, ...]


def _stable_uuid(source_document_id: str, kind: str, key: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"studyreg://{source_document_id}/{kind}/{key}")


def _section_number(heading: str) -> str | None:
    match = re.match(
        r"^\s*(§(?:\s*\d+(?:\s*[A-Za-z])?)?|Teil\s+[IVXLCDM\d]+|Kapitel\s+\d+|Anlage\s+[A-Z\d]+|Modul\s+[A-Za-z0-9.-]+)",
        heading,
        re.IGNORECASE,
    )
    return match.group(1).strip() if match else None


def _table_markdown(table: ExtractedTable) -> str:
    if table.markdown:
        return table.markdown
    grid: list[list[str]] = [
        ["" for _ in range(table.column_count)] for _ in range(table.row_count)
    ]
    for cell in table.cells:
        if 0 <= cell.row < table.row_count and 0 <= cell.column < table.column_count:
            grid[cell.row][cell.column] = cell.text
    if not grid:
        return ""
    widths = [max(1, *(len(row[col]) for row in grid)) for col in range(table.column_count)]
    lines: list[str] = []
    for row_index, row in enumerate(grid):
        lines.append(
            "| " + " | ".join(value.ljust(widths[col]) for col, value in enumerate(row)) + " |"
        )
        if row_index == 0:
            lines.append(
                "| " + " | ".join("-" * widths[col] for col in range(table.column_count)) + " |"
            )
    return "\n".join(lines)


def reconstruct_document(
    extraction: DocumentExtractionResult,
) -> ReconstructedDocument:
    """Reconstruct stable sections, paragraphs and tables without rewriting source text."""

    source_document_id = extraction.source_document_id
    sections: list[ReconstructedSection] = []
    paragraphs: list[ReconstructedParagraph] = []
    tables: list[ReconstructedTable] = []
    section_stack: list[tuple[int, ReconstructedSection]] = []
    display_order = 0

    for page in sorted(extraction.pages, key=lambda item: item.page_number):
        page_elements = [
            (block.reading_order_index, "block", block) for block in page.content_blocks
        ] + [(table.reading_order_index, "table", table) for table in page.tables]
        for _, element_kind, element in sorted(page_elements, key=lambda item: item[0]):
            if element_kind == "table":
                table = element
                current_section_key = section_stack[-1][1].key if section_stack else None
                table_key = f"{source_document_id}:table:{table.table_id}"
                rows: list[list[str]] = [
                    ["" for _ in range(table.column_count)] for _ in range(table.row_count)
                ]
                for cell in table.cells:
                    if 0 <= cell.row < table.row_count and 0 <= cell.column < table.column_count:
                        rows[cell.row][cell.column] = cell.text
                header_rows = [row for row in table.header_rows]
                merged_cells = [
                    {
                        "row": cell.row,
                        "column": cell.column,
                        "row_span": cell.row_span,
                        "column_span": cell.column_span,
                        "is_header": cell.is_header,
                    }
                    for cell in table.cells
                    if cell.row_span != 1 or cell.column_span != 1 or cell.is_header
                ]
                markdown = _table_markdown(table)
                tables.append(
                    ReconstructedTable(
                        id=_stable_uuid(source_document_id, "table", table_key),
                        key=table_key,
                        page_number=table.page_number,
                        section_key=current_section_key,
                        table_number=table.table_id,
                        caption=table.caption,
                        structured_data={
                            "rows": rows,
                            "headers": header_rows,
                            "merged_cells": merged_cells,
                        },
                        markdown_text=markdown or f"Table {table.table_id}",
                        extraction_metadata={
                            "table_id": table.table_id,
                            "reading_order_index": table.reading_order_index,
                            "bounding_box": table.bounding_box.model_dump(),
                            "warnings": [issue.model_dump() for issue in table.warnings],
                        },
                    )
                )
                continue

            block = element
            if block.block_type.value == "heading":
                heading_level = block.heading_level or 1
                while section_stack and section_stack[-1][0] >= heading_level:
                    section_stack.pop()
                parent_key = section_stack[-1][1].key if section_stack else None
                section_key = f"{source_document_id}:section:{block.block_id}"
                section_number = block.parent_section_id or _section_number(block.text)
                if section_stack:
                    section_path = f"{section_stack[-1][1].section_path} / {block.text}"
                else:
                    section_path = block.text
                section = ReconstructedSection(
                    id=_stable_uuid(source_document_id, "section", section_key),
                    key=section_key,
                    parent_key=parent_key,
                    section_number=section_number,
                    heading=block.text,
                    section_path=section_path,
                    display_order=display_order,
                    page_number=block.page_number,
                )
                display_order += 1
                sections.append(section)
                section_stack.append((heading_level, section))
            elif block.block_type.value in {
                "paragraph",
                "list_item",
                "caption",
                "footnote",
                "unknown",
            }:
                if not block.text.strip():
                    continue
                paragraph_key = f"{source_document_id}:paragraph:{block.block_id}"
                coord_sys = extraction.extraction_configuration.coordinate_system.value
                bbox_dict = (
                    {
                        **block.bounding_box.model_dump(),
                        "coordinate_system": coord_sys,
                    }
                    if block.bounding_box is not None
                    else None
                )
                paragraphs.append(
                    ReconstructedParagraph(
                        id=_stable_uuid(source_document_id, "paragraph", paragraph_key),
                        key=paragraph_key,
                        page_number=block.page_number,
                        section_key=section_stack[-1][1].key if section_stack else None,
                        paragraph_number=block.parent_section_id,
                        display_order=block.reading_order_index,
                        text=block.text,
                        bounding_box=bbox_dict,
                    )
                )

    return ReconstructedDocument(
        sections=tuple(sections),
        paragraphs=tuple(paragraphs),
        tables=tuple(tables),
    )
