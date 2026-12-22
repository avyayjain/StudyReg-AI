"""Protected visual citation detail and PDF page preview endpoints."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from studyreg.api.dependencies import (
    get_authorization_policy,
    get_current_human_principal,
    get_request_settings,
    map_authorization_error_to_response,
)
from studyreg.config import Settings
from studyreg.db import get_db_session
from studyreg.models import (
    Chunk,
    ChunkElement,
    DocumentPage,
    Institution,
    ProgramRegulationApplicability,
    Regulation,
    RegulationVersion,
    Section,
    SourceDocument,
    StudyProgram,
    Table,
)
from studyreg.schemas.citations import (
    CitationBoundingBoxResponse,
    CitationDetailResponse,
    CitationPageDimensionResponse,
)
from studyreg.security import AuthorizationError, AuthorizationPolicy, HumanPrincipal
from studyreg.storage.local import LocalDocumentStorage

router = APIRouter(tags=["citations"])


def _get_storage(settings: Settings) -> LocalDocumentStorage:
    return LocalDocumentStorage(
        document_storage_dir=settings.DOCUMENT_STORAGE_DIR,
        temp_storage_dir=settings.TEMP_STORAGE_DIR,
        data_dir=settings.DATA_DIR,
    )


def _authorize_document_in_program(
    session: Session,
    *,
    principal: HumanPrincipal,
    policy: AuthorizationPolicy,
    program_id: uuid.UUID,
    document_id: uuid.UUID,
) -> tuple[SourceDocument, RegulationVersion, Regulation] | JSONResponse:
    try:
        policy.require_program_access(
            principal,
            study_program_id=program_id,
            allow_public_only=False,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)

    program = session.get(StudyProgram, program_id)
    if program is None or not program.is_active:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Study program was not found.", "error_code": "PROGRAM_NOT_FOUND"},
        )
    institution = session.get(Institution, program.institution_id)
    if institution is None or not institution.is_active:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Study program was not found.", "error_code": "PROGRAM_NOT_FOUND"},
        )

    doc = session.get(SourceDocument, document_id)
    if doc is None:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Source document was not found.",
                "error_code": "DOCUMENT_NOT_FOUND",
            },
        )
    version = session.get(RegulationVersion, doc.regulation_version_id)
    if version is None:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Source document was not found.",
                "error_code": "DOCUMENT_NOT_FOUND",
            },
        )
    regulation = session.get(Regulation, version.regulation_id)
    if regulation is None or regulation.institution_id != program.institution_id:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "detail": "Source document was not found.",
                "error_code": "DOCUMENT_NOT_FOUND",
            },
        )

    as_of_date = datetime.now(UTC).date()
    if regulation.applicability_scope != "institution_wide":
        link = session.scalar(
            select(ProgramRegulationApplicability).where(
                ProgramRegulationApplicability.study_program_id == program_id,
                ProgramRegulationApplicability.regulation_id == regulation.id,
                ProgramRegulationApplicability.institution_id == program.institution_id,
                ProgramRegulationApplicability.regulation_applicability_scope
                == regulation.applicability_scope,
            )
        )
        if (
            link is None
            or (link.effective_from is not None and link.effective_from > as_of_date)
            or (link.effective_to is not None and link.effective_to < as_of_date)
        ):
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={
                    "detail": "Source document was not found.",
                    "error_code": "DOCUMENT_NOT_FOUND",
                },
            )

    try:
        policy.require_visibility_access(
            principal,
            study_program_id=program_id,
            visibility=regulation.visibility,
        )
    except AuthorizationError as exc:
        return map_authorization_error_to_response(exc)

    return doc, version, regulation


@router.get(
    "/api/v1/citations/{chunk_id}",
    response_model=CitationDetailResponse,
    summary="Inspect authorized citation provenance, visual bounding boxes, and preview metadata",
)
def get_citation_detail(
    chunk_id: uuid.UUID,
    program_id: Annotated[uuid.UUID, Query()],
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> CitationDetailResponse | JSONResponse:
    chunk = session.get(Chunk, chunk_id)
    if chunk is None:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Citation chunk was not found.", "error_code": "CITATION_NOT_FOUND"},
        )

    auth_result = _authorize_document_in_program(
        session,
        principal=principal,
        policy=policy,
        program_id=program_id,
        document_id=chunk.source_document_id,
    )
    if isinstance(auth_result, JSONResponse):
        return auth_result
    doc, version, regulation = auth_result

    section = session.get(Section, chunk.section_id) if chunk.section_id is not None else None
    pages = list(
        session.scalars(
            select(DocumentPage)
            .where(
                DocumentPage.source_document_id == doc.id,
                DocumentPage.page_number >= chunk.page_start,
                DocumentPage.page_number <= chunk.page_end,
            )
            .order_by(DocumentPage.page_number.asc())
        ).all()
    )

    page_dimensions: list[CitationPageDimensionResponse] = []
    for p in pages:
        meta = p.extraction_metadata or {}
        width_pts = meta.get("width_points")
        height_pts = meta.get("height_points")
        rot = meta.get("rotation_degrees", 0)
        page_dimensions.append(
            CitationPageDimensionResponse(
                page_number=p.page_number,
                width_points=float(width_pts) if isinstance(width_pts, (int, float)) else None,
                height_points=float(height_pts) if isinstance(height_pts, (int, float)) else None,
                rotation_degrees=int(rot) if isinstance(rot, int) else 0,
            )
        )

    boxes: list[CitationBoundingBoxResponse] = []
    chunk_meta = chunk.chunk_metadata or {}
    raw_regions = chunk_meta.get("visual_regions")
    if isinstance(raw_regions, list):
        for reg in raw_regions:
            if not isinstance(reg, dict):
                continue
            if {"x0", "y0", "x1", "y1"} <= reg.keys():
                boxes.append(
                    CitationBoundingBoxResponse(
                        page_number=int(reg.get("page_number", chunk.page_start)),
                        x0=float(reg["x0"]),
                        y0=float(reg["y0"]),
                        x1=float(reg["x1"]),
                        y1=float(reg["y1"]),
                        coordinate_system=str(reg.get("coordinate_system", "pdf_points_top_left")),
                        element_type=str(reg.get("element_type", "paragraph")),
                        element_id=(
                            str(reg["element_id"]) if reg.get("element_id") is not None else None
                        ),
                    )
                )

    # Fallback: inspect linked Table.extraction_metadata["bounding_box"] if chunk_metadata lacked it
    if not boxes:
        elements = list(
            session.scalars(
                select(ChunkElement)
                .where(ChunkElement.chunk_id == chunk.id)
                .order_by(ChunkElement.element_order.asc())
            ).all()
        )
        for el in elements:
            if el.element_type == "table" and el.table_id is not None:
                tbl = session.get(Table, el.table_id)
                t_meta = (tbl.extraction_metadata or {}) if tbl is not None else {}
                tbbox = t_meta.get("bounding_box")
                if isinstance(tbbox, dict) and {"x0", "y0", "x1", "y1"} <= tbbox.keys():
                    boxes.append(
                        CitationBoundingBoxResponse(
                            page_number=chunk.page_start,
                            x0=float(tbbox["x0"]),
                            y0=float(tbbox["y0"]),
                            x1=float(tbbox["x1"]),
                            y1=float(tbbox["y1"]),
                            coordinate_system=str(
                                tbbox.get("coordinate_system", "pdf_points_top_left")
                            ),
                            element_type="table",
                            element_id=str(el.table_id),
                        )
                    )

    preview_available = False
    preview_url: str | None = None
    if doc.active_preview_generation:
        try:
            gen_uuid = uuid.UUID(doc.active_preview_generation)
            storage = _get_storage(settings)
            inspection = storage.inspect_preview_generation_page(doc.id, gen_uuid, chunk.page_start)
            if inspection.exists and inspection.is_valid_png:
                preview_available = True
                preview_url = (
                    f"/api/v1/programs/{program_id}/documents/{doc.id}"
                    f"/pages/{chunk.page_start}/preview"
                )
        except (ValueError, OSError):
            preview_available = False

    return CitationDetailResponse(
        chunk_id=chunk.id,
        study_program_id=program_id,
        regulation_id=regulation.id,
        regulation_title=regulation.title,
        regulation_code=regulation.regulation_code,
        regulation_version_id=version.id,
        version_label=version.version_label,
        source_document_id=doc.id,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        section_id=chunk.section_id,
        section_path=section.section_path if section is not None else None,
        cited_text=chunk.content,
        language=chunk.language,
        coordinate_system="pdf_points_top_left",
        bounding_boxes=boxes,
        page_dimensions=page_dimensions,
        preview_available=preview_available,
        preview_url=preview_url,
    )


@router.get(
    "/api/v1/programs/{program_id}/documents/{document_id}/pages/{page_number}/preview",
    summary="Serve an authorized, immutable 150 DPI PNG page preview",
)
def get_document_page_preview(
    program_id: uuid.UUID,
    document_id: uuid.UUID,
    page_number: Annotated[int, Path(ge=1)],
    principal: Annotated[HumanPrincipal, Depends(get_current_human_principal)],
    policy: Annotated[AuthorizationPolicy, Depends(get_authorization_policy)],
    session: Annotated[Session, Depends(get_db_session)],
    settings: Annotated[Settings, Depends(get_request_settings)],
) -> Response:
    auth_result = _authorize_document_in_program(
        session,
        principal=principal,
        policy=policy,
        program_id=program_id,
        document_id=document_id,
    )
    if isinstance(auth_result, JSONResponse):
        return auth_result
    doc, _version, _regulation = auth_result

    if not doc.active_preview_generation:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Page preview is not available.", "error_code": "PREVIEW_NOT_FOUND"},
        )

    try:
        gen_uuid = uuid.UUID(doc.active_preview_generation)
    except ValueError:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Page preview is not available.", "error_code": "PREVIEW_NOT_FOUND"},
        )

    storage = _get_storage(settings)
    inspection = storage.inspect_preview_generation_page(doc.id, gen_uuid, page_number)
    if not inspection.exists or not inspection.is_valid_png:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Page preview is not available.", "error_code": "PREVIEW_NOT_FOUND"},
        )

    page_path = (
        settings.DATA_DIR
        / "pages"
        / str(doc.id)
        / "generations"
        / str(gen_uuid)
        / f"page_{page_number:04d}.png"
    )
    if not page_path.is_file():
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Page preview is not available.", "error_code": "PREVIEW_NOT_FOUND"},
        )

    return Response(
        content=page_path.read_bytes(),
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=300"},
    )
