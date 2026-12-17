"""Caller-owned-session persistence for reconstructed derived content."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from studyreg.ingestion.chunking import ChunkingResult
from studyreg.ingestion.reconstruction import ReconstructedDocument
from studyreg.models import (
    Chunk,
    ChunkElement,
    ChunkEmbedding,
    DocumentPage,
    Paragraph,
    Section,
    Table,
)


class DerivedContentRepository:
    """Insert validated derived corpus records inside a caller-owned transaction."""

    def insert(
        self,
        session: Session,
        *,
        source_document_id: uuid.UUID,
        reconstructed: ReconstructedDocument,
        chunks: ChunkingResult,
        embedding_vectors: Sequence[Sequence[float]],
        embedding_model_name: str,
    ) -> None:
        if len(embedding_vectors) != len(chunks.chunks):
            raise ValueError("Embedding vector count must match chunk count.")

        page_rows = list(
            session.scalars(
                select(DocumentPage)
                .where(DocumentPage.source_document_id == source_document_id)
                .order_by(DocumentPage.page_number.asc())
            ).all()
        )
        page_by_number = {page.page_number: page for page in page_rows}

        section_by_key: dict[str, Section] = {}
        for record in reconstructed.sections:
            section = Section(
                id=record.id,
                source_document_id=source_document_id,
                parent_section_id=(
                    section_by_key[record.parent_key].id if record.parent_key is not None else None
                ),
                section_number=record.section_number,
                heading=record.heading,
                section_path=record.section_path,
                display_order=record.display_order,
            )
            session.add(section)
            section_by_key[record.key] = section

        session.flush()

        paragraph_by_key: dict[str, Paragraph] = {}
        for record in reconstructed.paragraphs:
            page = page_by_number.get(record.page_number)
            if page is None:
                raise ValueError("Paragraph page is missing from persisted DocumentPage records.")
            section = section_by_key.get(record.section_key) if record.section_key else None
            paragraph = Paragraph(
                id=record.id,
                source_document_id=source_document_id,
                document_page_id=page.id,
                section_id=section.id if section is not None else None,
                paragraph_number=record.paragraph_number,
                display_order=record.display_order,
                text=record.text,
            )
            session.add(paragraph)
            paragraph_by_key[record.key] = paragraph

        table_by_key: dict[str, Table] = {}
        for record in reconstructed.tables:
            page = page_by_number.get(record.page_number)
            if page is None:
                raise ValueError("Table page is missing from persisted DocumentPage records.")
            section = section_by_key.get(record.section_key) if record.section_key else None
            table = Table(
                id=record.id,
                source_document_id=source_document_id,
                document_page_id=page.id,
                section_id=section.id if section is not None else None,
                table_number=record.table_number,
                caption=record.caption,
                structured_data=record.structured_data,
                markdown_text=record.markdown_text,
                extraction_metadata=record.extraction_metadata,
            )
            session.add(table)
            table_by_key[record.key] = table

        session.flush()

        chunk_by_key: dict[str, Chunk] = {}
        for index, record in enumerate(chunks.chunks):
            section = section_by_key.get(record.section_key) if record.section_key else None
            chunk = Chunk(
                id=record.id,
                source_document_id=source_document_id,
                section_id=section.id if section is not None else None,
                content=record.content,
                language=record.language,
                chunk_index=record.chunk_index,
                page_start=record.page_start,
                page_end=record.page_end,
                token_count=record.token_count,
                chunk_metadata=record.chunk_metadata,
            )
            session.add(chunk)
            chunk_by_key[record.key] = chunk

            vector = embedding_vectors[index]
            session.add(
                ChunkEmbedding(
                    chunk_id=record.id,
                    model_name=embedding_model_name,
                    dimensions=len(vector),
                    embedding=list(vector),
                )
            )

        session.flush()

        for record in chunks.chunks:
            chunk = chunk_by_key[record.key]
            for element in record.elements:
                paragraph = paragraph_by_key.get(element.element_key)
                table = table_by_key.get(element.element_key)
                if element.element_type == "paragraph":
                    if paragraph is None:
                        raise ValueError("Chunk paragraph provenance is missing.")
                    session.add(
                        ChunkElement(
                            source_document_id=source_document_id,
                            chunk_id=chunk.id,
                            element_type="paragraph",
                            paragraph_id=paragraph.id,
                            table_id=None,
                            element_order=element.element_order,
                        )
                    )
                elif element.element_type == "table":
                    if table is None:
                        raise ValueError("Chunk table provenance is missing.")
                    session.add(
                        ChunkElement(
                            source_document_id=source_document_id,
                            chunk_id=chunk.id,
                            element_type="table",
                            paragraph_id=None,
                            table_id=table.id,
                            element_order=element.element_order,
                        )
                    )
                else:
                    raise ValueError("Unsupported chunk element type.")

        session.flush()
