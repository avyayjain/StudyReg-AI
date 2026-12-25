"""Offline local PDF inspection, deterministic dataset splitting, and readiness auditing."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from studyreg.eval.corpus import CorpusSourceMapping
from studyreg.eval.dataset import GoldenDataset, GoldenEvaluationCase

EvalSplit = Literal["dev", "test"]
_PDF_MAGIC = b"%PDF-"


@dataclass(frozen=True, slots=True)
class LocalPdfInspection:
    """Verified offline inspection metadata for a manually downloaded PDF."""

    local_relative_path: str
    byte_size: int
    sha256_checksum: str
    is_pdf_header_valid: bool


@dataclass(frozen=True, slots=True)
class DatasetReadinessAudit:
    """Readiness audit summarizing provenance tiers, mapping coverage, and splits."""

    is_ready_for_real_eval: bool
    is_synthetic_example: bool
    case_count: int
    provenance_counts: dict[str, int]
    split_counts: dict[str, int]
    split_assignments: dict[str, EvalSplit]
    unmapped_references: tuple[str, ...]
    issues: tuple[str, ...]


def inspect_local_pdf_artifact(pdf_path: Path, *, corpus_root: Path) -> LocalPdfInspection:
    """Inspect a local PDF inside corpus_root without modifying it or using the network."""
    resolved_root = corpus_root.resolve()
    resolved_file = pdf_path.resolve()
    if not resolved_file.is_relative_to(resolved_root):
        raise ValueError(f"Path escapes corpus_root: {pdf_path}")
    if not resolved_file.exists() or not resolved_file.is_file():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    with resolved_file.open("rb") as fh:
        header = fh.read(len(_PDF_MAGIC))
        fh.seek(0)
        digest = hashlib.sha256()
        byte_size = 0
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
            byte_size += len(chunk)

    rel = resolved_file.relative_to(resolved_root).as_posix()
    return LocalPdfInspection(
        local_relative_path=rel,
        byte_size=byte_size,
        sha256_checksum=digest.hexdigest(),
        is_pdf_header_valid=(header == _PDF_MAGIC),
    )


def _regulation_family_key(case: GoldenEvaluationCase) -> str:
    """Group related regulation versions and amendments together to prevent split leakage."""
    if case.expected_regulation_ids:
        return "reg:" + ",".join(sorted(str(rid) for rid in case.expected_regulation_ids))
    return f"prog:{case.institution_id}:{case.study_program_id}"


def assign_evaluation_splits(
    dataset: GoldenDataset,
    *,
    dev_ratio: float = 0.4,
) -> dict[str, EvalSplit]:
    """Deterministically assign each case to 'dev' or 'test' grouped by regulation family."""
    if not (0.0 < dev_ratio < 1.0):
        raise ValueError("dev_ratio must lie strictly between 0 and 1.")

    assignments: dict[str, EvalSplit] = {}
    for case in dataset.cases:
        family_key = _regulation_family_key(case)
        bucket = int(hashlib.sha256(family_key.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF
        assignments[case.case_id] = "dev" if bucket < dev_ratio else "test"
    return assignments


def load_source_mappings(mappings_path: Path) -> list[CorpusSourceMapping]:
    """Load persisted CorpusSourceMapping JSON list from disk."""
    if not mappings_path.exists():
        raise FileNotFoundError(f"Source mappings file not found: {mappings_path}")
    raw = json.loads(mappings_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Source mappings JSON must be a list of CorpusSourceMapping objects.")
    return [CorpusSourceMapping.model_validate(item) for item in raw]


def _classify_provenance(provenance: str) -> str:
    lowered = provenance.strip().lower()
    if lowered.startswith("gold-verified:"):
        return "gold_verified"
    if lowered.startswith("human-reviewed:"):
        return "human_reviewed"
    if lowered.startswith("machine-candidate:"):
        return "machine_candidate"
    return "other"


def audit_dataset_readiness(
    dataset: GoldenDataset,
    *,
    mappings: list[CorpusSourceMapping] | None = None,
    dev_ratio: float = 0.4,
) -> DatasetReadinessAudit:
    """Audit provenance tiers, DB mapping coverage, and leakage-free splits."""
    provenance_counts = {
        "gold_verified": 0,
        "human_reviewed": 0,
        "machine_candidate": 0,
        "other": 0,
    }
    issues: list[str] = []
    unmapped: list[str] = []

    if dataset.is_synthetic_example:
        issues.append("Dataset is marked is_synthetic_example=true; not valid for real eval gate.")

    mapped_regs: set[uuid.UUID] = set()
    mapped_vers: set[uuid.UUID] = set()
    mapped_docs: set[uuid.UUID] = set()
    if mappings is not None:
        mapped_regs = {m.regulation_id for m in mappings}
        mapped_vers = {m.regulation_version_id for m in mappings}
        mapped_docs = {m.source_document_id for m in mappings}

    for case in dataset.cases:
        tier = _classify_provenance(case.annotation_provenance)
        provenance_counts[tier] += 1
        if mappings is not None:
            for rid in case.expected_regulation_ids:
                if rid not in mapped_regs:
                    unmapped.append(f"{case.case_id}:regulation_id:{rid}")
            for vid in case.expected_version_ids:
                if vid not in mapped_vers:
                    unmapped.append(f"{case.case_id}:version_id:{vid}")
            for did in case.expected_source_document_ids:
                if did not in mapped_docs:
                    unmapped.append(f"{case.case_id}:source_document_id:{did}")

    if unmapped:
        issues.append(f"{len(unmapped)} expected UUID reference(s) missing from source mappings.")
    if provenance_counts["gold_verified"] == 0:
        issues.append("No gold-verified cases present (two-reviewer sign-off required).")

    splits = assign_evaluation_splits(dataset, dev_ratio=dev_ratio)
    split_counts = {
        "dev": sum(1 for v in splits.values() if v == "dev"),
        "test": sum(1 for v in splits.values() if v == "test"),
    }

    ready = (
        not dataset.is_synthetic_example
        and len(unmapped) == 0
        and provenance_counts["gold_verified"] == len(dataset.cases)
    )
    return DatasetReadinessAudit(
        is_ready_for_real_eval=ready,
        is_synthetic_example=dataset.is_synthetic_example,
        case_count=len(dataset.cases),
        provenance_counts=provenance_counts,
        split_counts=split_counts,
        split_assignments=splits,
        unmapped_references=tuple(unmapped),
        issues=tuple(issues),
    )
