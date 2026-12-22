"""Cited Q&A, evidence context builder, and safe abstention package."""

from studyreg.qa.evidence import (
    EvidenceContextBuilder,
    detect_evidence_conflict,
    neutralize_untrusted_chunk,
)
from studyreg.qa.orchestrator import (
    CrossReferenceOrchestrator,
    OrchestratedRetrievalResult,
    OrchestratorConfig,
)
from studyreg.qa.provider import (
    AnswerGenerationProvider,
    LLMAnswerGenerationProvider,
    MockAnswerGenerationProvider,
    format_untrusted_context_blocks,
)
from studyreg.qa.schemas import (
    AbstentionReason,
    EvidenceBundle,
    EvidenceItem,
    GeneratedAnswerDraft,
    QACitation,
    QAResult,
    QAStatus,
)
from studyreg.qa.service import QuestionAnsweringService

__all__ = [
    "AbstentionReason",
    "AnswerGenerationProvider",
    "CrossReferenceOrchestrator",
    "EvidenceBundle",
    "EvidenceContextBuilder",
    "EvidenceItem",
    "GeneratedAnswerDraft",
    "LLMAnswerGenerationProvider",
    "MockAnswerGenerationProvider",
    "OrchestratedRetrievalResult",
    "OrchestratorConfig",
    "QACitation",
    "QAResult",
    "QAStatus",
    "QuestionAnsweringService",
    "detect_evidence_conflict",
    "format_untrusted_context_blocks",
    "neutralize_untrusted_chunk",
]
