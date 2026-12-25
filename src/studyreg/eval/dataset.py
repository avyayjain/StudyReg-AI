"""Versioned Golden Evaluation Dataset schema, validation, and fingerprinting."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EvalLanguage = Literal["de", "en", "mixed"]
AnswerabilityLabel = Literal["answerable", "unanswerable"]


class ExpectedPageRange(BaseModel):
    """Expected 1-based inclusive PDF page range for a gold citation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_start: int = Field(ge=1)
    page_end: int = Field(ge=1)

    @model_validator(mode="after")
    def _validate_range(self) -> ExpectedPageRange:
        if self.page_end < self.page_start:
            raise ValueError("page_end must be >= page_start.")
        return self


class CrossReferenceChainExpectation(BaseModel):
    """Expected bounded multi-regulation traversal chain for a gold case."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_hops: int = Field(ge=0, le=4)
    expected_target_regulation_ids: list[uuid.UUID] = Field(default_factory=list)
    expected_relationship_types: list[str] = Field(default_factory=list)


class GoldenEvaluationCase(BaseModel):
    """One annotated German/English regulation evaluation case."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str = Field(min_length=1, max_length=128)
    language: EvalLanguage
    question: str = Field(min_length=3, max_length=2000)
    study_program_id: uuid.UUID
    institution_id: uuid.UUID
    regulation_version_id: uuid.UUID | None = None
    effective_on: date | None = None
    cohort_context: str | None = Field(default=None, max_length=256)

    answerability: AnswerabilityLabel
    expected_answer_facts: list[str] = Field(default_factory=list)
    expected_regulation_ids: list[uuid.UUID] = Field(default_factory=list)
    expected_version_ids: list[uuid.UUID] = Field(default_factory=list)
    expected_source_document_ids: list[uuid.UUID] = Field(default_factory=list)
    expected_section_identifiers: list[str] = Field(default_factory=list)
    expected_page_ranges: list[ExpectedPageRange] = Field(default_factory=list)
    expected_chunk_ids: list[uuid.UUID] = Field(default_factory=list)

    cross_reference_chain: CrossReferenceChainExpectation | None = None
    expect_conflict: bool = False
    expected_abstention_reason: str | None = Field(default=None, max_length=64)
    expect_access_denied: bool = False
    annotation_provenance: str = Field(min_length=1, max_length=256)
    reviewer_notes: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _validate_case_contract(self) -> GoldenEvaluationCase:
        if not self.case_id.strip():
            raise ValueError("case_id must not be blank.")
        if not self.question.strip():
            raise ValueError("question must not be blank.")
        if self.answerability == "unanswerable" and not (
            self.expected_abstention_reason or self.expect_access_denied
        ):
            raise ValueError(
                "unanswerable cases must specify expected_abstention_reason "
                "or expect_access_denied."
            )
        if self.answerability == "answerable" and not (
            self.expected_answer_facts
            or self.expected_regulation_ids
            or self.expected_chunk_ids
            or self.expected_source_document_ids
        ):
            raise ValueError(
                "answerable cases must specify expected_answer_facts or expected citation targets."
            )
        return self


class GoldenDataset(BaseModel):
    """Versioned collection of GoldenEvaluationCase records."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = Field(default="1.0.0", min_length=1)
    dataset_name: str = Field(min_length=1, max_length=128)
    dataset_version: str = Field(min_length=1, max_length=64)
    is_synthetic_example: bool = False
    description: str | None = Field(default=None, max_length=1000)
    cases: list[GoldenEvaluationCase] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_unique_case_ids(self) -> GoldenDataset:
        seen: set[str] = set()
        duplicates: list[str] = []
        for case in self.cases:
            if case.case_id in seen:
                duplicates.append(case.case_id)
            seen.add(case.case_id)
        if duplicates:
            raise ValueError(f"Duplicate case_id values found: {sorted(set(duplicates))}")
        return self


def compute_dataset_fingerprint(dataset: GoldenDataset) -> str:
    """Compute a deterministic SHA-256 fingerprint over the canonicalized dataset."""
    canonical = json.dumps(
        dataset.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def resolve_dataset_file(dataset_path: Path) -> Path:
    """Resolve a dataset directory or JSON file path without guessing across ambiguous files."""
    if not dataset_path.exists():
        raise FileNotFoundError(f"Dataset path does not exist: {dataset_path}")
    if dataset_path.is_file():
        return dataset_path
    if dataset_path.is_dir():
        preferred = dataset_path / "dataset.json"
        if preferred.is_file():
            return preferred
        json_files = sorted(p for p in dataset_path.glob("*.json") if p.is_file())
        if len(json_files) == 1:
            return json_files[0]
        if not json_files:
            raise FileNotFoundError(f"No JSON dataset files found in directory: {dataset_path}")
        raise ValueError(
            f"Multiple JSON files found in {dataset_path}; expected 'dataset.json' or a file path."
        )
    raise ValueError(f"Unsupported dataset path: {dataset_path}")


def load_golden_dataset(dataset_path: Path) -> tuple[GoldenDataset, str]:
    """Load, validate, and fingerprint a GoldenDataset from a file or directory."""
    resolved = resolve_dataset_file(dataset_path)
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    dataset = GoldenDataset.model_validate(raw)
    return dataset, compute_dataset_fingerprint(dataset)


def export_dataset_json_schema(output_path: Path) -> None:
    """Write the canonical JSON Schema for GoldenDataset."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    schema = GoldenDataset.model_json_schema()
    output_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
