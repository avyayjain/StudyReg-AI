"""Same-institution target resolution for extracted legal cross-references."""

from __future__ import annotations

import uuid
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from studyreg.crossref.extractor import CrossReferenceDisambiguator
from studyreg.crossref.schemas import ExtractedCrossReference
from studyreg.models import Regulation, RegulationVersion, Section, SourceDocument


class CrossReferenceResolver:
    """Resolves extracted references against same-institution regulations and sections."""

    def __init__(self, disambiguator: CrossReferenceDisambiguator | None = None) -> None:
        self._disambiguator = disambiguator

    def resolve(
        self,
        session: Session,
        *,
        institution_id: uuid.UUID,
        references: list[ExtractedCrossReference],
    ) -> list[ExtractedCrossReference]:
        if not references or not hasattr(session, "scalars"):
            return list(references)

        # Strictly scope candidate regulations to the same institution_id
        regs = list(
            session.scalars(
                select(Regulation).where(Regulation.institution_id == institution_id)
            ).all()
        )
        reg_by_id = {r.id: r for r in regs}

        # Preload current versions for same-institution regulations
        versions = list(
            session.scalars(
                select(RegulationVersion)
                .join(Regulation, RegulationVersion.regulation_id == Regulation.id)
                .where(
                    Regulation.institution_id == institution_id,
                    RegulationVersion.is_current.is_(True),
                )
            ).all()
        )
        current_version_by_reg: dict[uuid.UUID, RegulationVersion] = {
            v.regulation_id: v for v in versions
        }

        resolved_list: list[ExtractedCrossReference] = []
        for ref in references:
            candidate_regs = self._match_regulations(ref, regs, reg_by_id)
            if not candidate_regs:
                resolved_list.append(ref)
                continue

            if len(candidate_regs) == 1:
                target_reg = candidate_regs[0]
                target_ver = current_version_by_reg.get(target_reg.id)
                target_sec_id = (
                    self._match_section_id(session, target_ver.id, ref.normalized_identifier)
                    if target_ver is not None
                    else None
                )
                resolved_list.append(
                    replace(
                        ref,
                        resolution_status="resolved",
                        review_status="resolved",
                        target_regulation_id=target_reg.id,
                        target_regulation_version_id=target_ver.id if target_ver else None,
                        target_section_id=target_sec_id,
                        candidate_target_ids=(target_reg.id,),
                    )
                )
                continue

            # Ambiguous across multiple regulations
            candidate_ids = tuple(r.id for r in candidate_regs)
            chosen_id: uuid.UUID | None = None
            if self._disambiguator is not None:
                descriptions = [
                    (r.id, f"{r.title} ({r.regulation_code or 'no-code'})") for r in candidate_regs
                ]
                picked = self._disambiguator.disambiguate(ref, descriptions)
                if picked in candidate_ids:
                    chosen_id = picked

            if chosen_id is not None:
                target_ver = current_version_by_reg.get(chosen_id)
                target_sec_id = (
                    self._match_section_id(session, target_ver.id, ref.normalized_identifier)
                    if target_ver is not None
                    else None
                )
                resolved_list.append(
                    replace(
                        ref,
                        resolution_status="resolved",
                        review_status="resolved",
                        target_regulation_id=chosen_id,
                        target_regulation_version_id=target_ver.id if target_ver else None,
                        target_section_id=target_sec_id,
                        candidate_target_ids=candidate_ids,
                    )
                )
            else:
                resolved_list.append(
                    replace(
                        ref,
                        resolution_status="ambiguous",
                        review_status="detected",
                        candidate_target_ids=candidate_ids,
                    )
                )

        return resolved_list

    @staticmethod
    def _match_regulations(
        ref: ExtractedCrossReference,
        regs: list[Regulation],
        reg_by_id: dict[uuid.UUID, Regulation],
    ) -> list[Regulation]:
        if ref.target_hint:
            hint_lower = ref.target_hint.lower()
            matches = [
                r
                for r in regs
                if (r.regulation_code and r.regulation_code.lower() in hint_lower)
                or hint_lower in r.title.lower()
                or r.title.lower() in hint_lower
            ]
            if matches:
                return matches
            # Explicit hint did not match any regulation in this institution -> unresolved
            return []

        # Self-regulation reference when no external regulation hint is given
        source_reg = reg_by_id.get(ref.source_regulation_id)
        return [source_reg] if source_reg is not None else []

    @staticmethod
    def _match_section_id(
        session: Session,
        regulation_version_id: uuid.UUID,
        normalized_identifier: str,
    ) -> uuid.UUID | None:
        base_id = normalized_identifier.split(" Abs.")[0].split(" S.")[0].strip().lower()
        sections = list(
            session.scalars(
                select(Section)
                .join(SourceDocument, Section.source_document_id == SourceDocument.id)
                .where(SourceDocument.regulation_version_id == regulation_version_id)
            ).all()
        )
        for sec in sections:
            if sec.section_number and sec.section_number.strip().lower() == base_id:
                return sec.id
            if sec.heading and base_id in sec.heading.lower():
                return sec.id
        return None
