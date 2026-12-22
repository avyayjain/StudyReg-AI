"""Deterministic German/English legal cross-reference extraction and normalization."""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from studyreg.crossref.schemas import (
    CrossReferenceRelationshipType,
    ExtractedCrossReference,
)
from studyreg.ingestion.reconstruction import ReconstructedDocument

# Deterministic German & English legal reference patterns
_DE_SECTION_RE = re.compile(
    r"(?P<full>§§?\s*\d+[a-zA-Z]?(?:\s*(?:Abs\.|Absatz)\s*\d+)?(?:\s*(?:S\.|Satz)\s*\d+)?)"
    r"(?:\s+(?:der\s+)?(?P<hint>[A-ZÄÖÜ]{2,10}|[A-Za-zäöüÄÖÜß-]+ordnung))?",
    re.UNICODE,
)
_DE_ANNEX_RE = re.compile(
    r"(?P<full>(?:Anlage|Teil|Kapitel|Abschnitt|Artikel|Art\.)\s+[IVXLCDM\d]+[a-zA-Z]?)"
    r"(?:\s+(?:der\s+)?(?P<hint>[A-ZÄÖÜ]{2,10}|[A-Za-zäöüÄÖÜß-]+ordnung))?",
    re.IGNORECASE,
)
_EN_SECTION_RE = re.compile(
    r"(?P<full>(?:Section|Article|Chapter|Part|Appendix|Annex)\s+\d+(?:\.\d+)*[a-zA-Z]?)"
    r"(?:\s+of\s+(?:the\s+)?(?P<hint>[A-Za-z0-9\s-]{3,50}?(?:regulations?|ordinance|code|APO|FPO)))?",
    re.IGNORECASE,
)

# Explicit relationship cues (never infer SUPERSEDES/REPEALS from mere mention)
_AMENDS_CUE_RE = re.compile(
    r"\b(?:ändert|geändert\s+durch|änderungsordnung|amends|amended\s+by|amending)\b",
    re.IGNORECASE,
)
_SUPERSEDES_CUE_RE = re.compile(
    r"\b(?:ersetzt|tritt\s+an\s+die\s+stelle|supersedes|replaces)\b",
    re.IGNORECASE,
)
_REPEALS_CUE_RE = re.compile(
    r"\b(?:hebt\s+.*\s+auf|tritt\s+außer\s+kraft|aufgehoben|repeals|revokes)\b",
    re.IGNORECASE,
)
_TRANSITIONAL_CUE_RE = re.compile(
    r"\b(?:übergangsbestimmung\w*|übergangsregelung\w*|transitional\s+provision\w*)\b",
    re.IGNORECASE,
)
_SUPPLEMENTS_CUE_RE = re.compile(
    r"\b(?:ergänzt|ergänzungsordnung|supplements|supplemental)\b",
    re.IGNORECASE,
)
_IMPLEMENTS_CUE_RE = re.compile(
    r"\b(?:durchführungsbestimmung\w*|ausführungsbestimmung\w*|implements)\b",
    re.IGNORECASE,
)


def normalize_legal_identifier(raw: str) -> tuple[str, str]:
    """Normalize a raw legal reference string into (ref_type, normalized_identifier)."""
    cleaned = re.sub(r"\s+", " ", raw.strip())
    if cleaned.startswith("§"):
        # Normalize '§12 Abs. 3' -> '§ 12 Abs. 3'
        norm = re.sub(r"^§§?\s*", "§ ", cleaned)
        norm = re.sub(r"\bAbsatz\b", "Abs.", norm, flags=re.IGNORECASE)
        norm = re.sub(r"\bSatz\b", "S.", norm, flags=re.IGNORECASE)
        return "section", norm
    lower = cleaned.lower()
    if lower.startswith(("section ", "artikel ", "article ", "art. ")):
        norm = re.sub(r"^(?:art\.|artikel)\s+", "Article ", cleaned, flags=re.IGNORECASE)
        norm = re.sub(r"^section\s+", "Section ", norm, flags=re.IGNORECASE)
        return "section", norm
    if lower.startswith(("anlage ", "appendix ", "annex ")):
        return "annex", cleaned
    if lower.startswith(("teil ", "kapitel ", "abschnitt ", "chapter ", "part ")):
        return "part", cleaned
    return "regulation", cleaned


def classify_relationship_type(context_window: str) -> tuple[CrossReferenceRelationshipType, float]:
    """Classify relationship conservatively based on explicit textual cues."""
    if _REPEALS_CUE_RE.search(context_window):
        return "REPEALS", 0.85
    if _SUPERSEDES_CUE_RE.search(context_window):
        return "SUPERSEDES", 0.85
    if _AMENDS_CUE_RE.search(context_window):
        return "AMENDS", 0.85
    if _TRANSITIONAL_CUE_RE.search(context_window):
        return "TRANSITIONAL_RULE_FOR", 0.80
    if _IMPLEMENTS_CUE_RE.search(context_window):
        return "IMPLEMENTS", 0.80
    if _SUPPLEMENTS_CUE_RE.search(context_window):
        return "SUPPLEMENTS", 0.80
    return "REFERENCES", 0.90


@runtime_checkable
class CrossReferenceDisambiguator(Protocol):
    """Optional model-assisted disambiguator for ambiguous cross-reference candidates."""

    def disambiguate(
        self,
        reference: ExtractedCrossReference,
        candidate_descriptions: Sequence[tuple[uuid.UUID, str]],
    ) -> uuid.UUID | None: ...


class CrossReferenceExtractor:
    """Deterministic German and English legal cross-reference extractor."""

    def extract_from_text(
        self,
        text: str,
        *,
        source_document_id: uuid.UUID,
        source_regulation_id: uuid.UUID,
        source_regulation_version_id: uuid.UUID,
        source_page_number: int,
        source_section_id: uuid.UUID | None = None,
        source_paragraph_id: uuid.UUID | None = None,
    ) -> list[ExtractedCrossReference]:
        results: list[ExtractedCrossReference] = []
        seen_keys: set[tuple[str, str, str]] = set()

        for pattern in (_DE_SECTION_RE, _DE_ANNEX_RE, _EN_SECTION_RE):
            for match in pattern.finditer(text):
                full_ref = match.group("full").strip()
                hint = match.group("hint").strip() if match.group("hint") else None
                ref_type, norm_id = normalize_legal_identifier(full_ref)

                # Local context window for relationship cue classification
                start = max(0, match.start() - 80)
                end = min(len(text), match.end() + 80)
                rel_type, confidence = classify_relationship_type(text[start:end])

                dedup_key = (norm_id.lower(), (hint or "").lower(), rel_type)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                referenced_text = match.group(0).strip()
                results.append(
                    ExtractedCrossReference(
                        source_document_id=source_document_id,
                        source_regulation_id=source_regulation_id,
                        source_regulation_version_id=source_regulation_version_id,
                        source_page_number=source_page_number,
                        source_section_id=source_section_id,
                        source_paragraph_id=source_paragraph_id,
                        referenced_text=referenced_text,
                        normalized_ref_type=ref_type,
                        normalized_identifier=norm_id,
                        relationship_type=rel_type,
                        extraction_method="deterministic_regex",
                        confidence=confidence,
                        resolution_status="unresolved",
                        review_status="detected",
                        target_hint=hint,
                    )
                )
        return results

    def extract_from_reconstructed(
        self,
        reconstructed: ReconstructedDocument,
        *,
        source_document_id: uuid.UUID,
        source_regulation_id: uuid.UUID,
        source_regulation_version_id: uuid.UUID,
    ) -> list[ExtractedCrossReference]:
        section_id_by_key = {sec.key: sec.id for sec in reconstructed.sections}
        all_refs: list[ExtractedCrossReference] = []
        for para in reconstructed.paragraphs:
            sec_id = section_id_by_key.get(para.section_key) if para.section_key else None
            all_refs.extend(
                self.extract_from_text(
                    para.text,
                    source_document_id=source_document_id,
                    source_regulation_id=source_regulation_id,
                    source_regulation_version_id=source_regulation_version_id,
                    source_page_number=para.page_number,
                    source_section_id=sec_id,
                    source_paragraph_id=para.id,
                )
            )
        return all_refs
