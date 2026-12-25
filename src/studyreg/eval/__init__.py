"""StudyReg AI Phase 2C evaluation harness, golden dataset validation, and runtime readiness."""

from studyreg.eval.corpus import (
    CorpusSourceMapping,
    CorpusSourceRecord,
    CorpusSourceRegistry,
    CorpusValidationIssue,
    CorpusValidationReport,
    compute_registry_fingerprint,
    export_source_registry_json_schema,
    load_corpus_registry,
    validate_corpus_registry,
)
from studyreg.eval.corpus_import import (
    DatasetReadinessAudit,
    LocalPdfInspection,
    assign_evaluation_splits,
    audit_dataset_readiness,
    inspect_local_pdf_artifact,
    load_source_mappings,
)
from studyreg.eval.dataset import (
    GoldenDataset,
    GoldenEvaluationCase,
    compute_dataset_fingerprint,
    export_dataset_json_schema,
    load_golden_dataset,
)
from studyreg.eval.qa_runner import QACaseEvalResult, QAEvalSummary, QAEvaluationRunner
from studyreg.eval.readiness import ComponentReadinessRow, inspect_runtime_readiness
from studyreg.eval.reporting import (
    EvaluationReport,
    QualityGateResult,
    build_evaluation_report,
    evaluate_quality_gates,
    load_and_render_report,
    render_markdown_report,
    write_evaluation_report,
)
from studyreg.eval.retrieval_runner import (
    ALL_RETRIEVAL_MODES,
    RetrievalCaseResult,
    RetrievalEvaluationRunner,
    RetrievalModeSummary,
)

__all__ = [
    "ALL_RETRIEVAL_MODES",
    "ComponentReadinessRow",
    "CorpusSourceMapping",
    "CorpusSourceRecord",
    "CorpusSourceRegistry",
    "CorpusValidationIssue",
    "CorpusValidationReport",
    "DatasetReadinessAudit",
    "EvaluationReport",
    "GoldenDataset",
    "GoldenEvaluationCase",
    "LocalPdfInspection",
    "QACaseEvalResult",
    "QAEvalSummary",
    "QAEvaluationRunner",
    "QualityGateResult",
    "RetrievalCaseResult",
    "RetrievalEvaluationRunner",
    "RetrievalModeSummary",
    "assign_evaluation_splits",
    "audit_dataset_readiness",
    "build_evaluation_report",
    "compute_dataset_fingerprint",
    "compute_registry_fingerprint",
    "evaluate_quality_gates",
    "export_dataset_json_schema",
    "export_source_registry_json_schema",
    "inspect_local_pdf_artifact",
    "inspect_runtime_readiness",
    "load_and_render_report",
    "load_corpus_registry",
    "load_golden_dataset",
    "load_source_mappings",
    "render_markdown_report",
    "validate_corpus_registry",
    "write_evaluation_report",
]
