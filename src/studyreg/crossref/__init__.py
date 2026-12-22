"""Legal cross-reference extraction and resolution package."""

from studyreg.crossref.extractor import (
    CrossReferenceDisambiguator,
    CrossReferenceExtractor,
    classify_relationship_type,
    normalize_legal_identifier,
)
from studyreg.crossref.resolver import CrossReferenceResolver
from studyreg.crossref.schemas import (
    CrossReferenceRelationshipType,
    CrossReferenceResolutionStatus,
    CrossReferenceReviewStatus,
    ExtractedCrossReference,
)

__all__ = [
    "CrossReferenceDisambiguator",
    "CrossReferenceExtractor",
    "CrossReferenceRelationshipType",
    "CrossReferenceResolutionStatus",
    "CrossReferenceResolver",
    "CrossReferenceReviewStatus",
    "ExtractedCrossReference",
    "classify_relationship_type",
    "normalize_legal_identifier",
]
