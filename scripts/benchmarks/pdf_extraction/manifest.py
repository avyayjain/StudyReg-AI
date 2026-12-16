"""Dataset manifest and gold-annotation validation without exposing local filenames."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

DOC_ID_PATTERN = re.compile(r"^DOC-[A-Z]{2}-[0-9]{2,4}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_CATEGORIES = frozenset(
    {"digital_text", "scanned", "mixed", "table_heavy", "complex_layout"}
)
ALLOWED_LANGUAGES = frozenset({"de", "en", "bilingual"})
ALLOWED_LAYOUT_TYPES = frozenset({"single_column", "multi_column"})

TARGET_MIN_DOCS = 5
TARGET_MIN_PAGES = 80
TARGET_MIN_SINGLE_DOC_PAGES = 80
TARGET_MIN_ANNOTATED_PAGES = 20
TARGET_MIN_ANNOTATED_TABLES = 3


class ManifestValidationError(ValueError):
    """Raised when a benchmark dataset manifest or gold annotation file is invalid."""


def validate_safe_relpath(raw_path: str) -> str:
    """Validate that `local_relpath` is strictly relative and cannot traverse directories."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\\" in raw_path:
        raise ManifestValidationError("local_relpath must be a relative POSIX path without '\\'.")
    if "\x00" in raw_path:
        raise ManifestValidationError("local_relpath contains NUL byte.")
    if raw_path.startswith("/") or (len(raw_path) >= 2 and raw_path[1] == ":"):
        raise ManifestValidationError("local_relpath must not be absolute or drive-prefixed.")
    posix = PurePosixPath(raw_path)
    if any(part in ("", ".", "..") for part in posix.parts):
        raise ManifestValidationError("local_relpath must not contain empty or traversal segments.")
    return posix.as_posix()


@dataclass(frozen=True, slots=True)
class ManifestDocument:
    """Single document entry in the local benchmark manifest."""

    doc_id: str
    category: str
    language: str
    page_count: int
    file_size_bytes: int
    sha256: str
    local_relpath: str
    is_runtime_gate_80p: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ManifestDocument:
        """Validate and construct a ManifestDocument."""
        doc_id = str(data.get("doc_id", ""))
        if not DOC_ID_PATTERN.fullmatch(doc_id):
            raise ManifestValidationError(f"Invalid opaque doc_id: {doc_id!r}")
        category = str(data.get("category", ""))
        if category not in ALLOWED_CATEGORIES:
            raise ManifestValidationError(f"Invalid category for {doc_id}: {category!r}")
        language = str(data.get("language", ""))
        if language not in ALLOWED_LANGUAGES:
            raise ManifestValidationError(f"Invalid language for {doc_id}: {language!r}")
        page_count = data.get("page_count")
        if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 1:
            raise ManifestValidationError(f"Invalid page_count for {doc_id}")
        file_size = data.get("file_size_bytes")
        if isinstance(file_size, bool) or not isinstance(file_size, int) or file_size < 1:
            raise ManifestValidationError(f"Invalid file_size_bytes for {doc_id}")
        sha256 = str(data.get("sha256", "")).lower()
        if not SHA256_PATTERN.fullmatch(sha256):
            raise ManifestValidationError(f"Invalid sha256 for {doc_id}")
        relpath = validate_safe_relpath(str(data.get("local_relpath", "")))
        return cls(
            doc_id=doc_id,
            category=category,
            language=language,
            page_count=page_count,
            file_size_bytes=file_size,
            sha256=sha256,
            local_relpath=relpath,
            is_runtime_gate_80p=bool(data.get("is_runtime_gate_80p", False)),
        )


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    """Validated collection of opaque benchmark documents."""

    schema_version: str
    documents: list[ManifestDocument] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> DatasetManifest:
        """Load and validate a JSON manifest file."""
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DatasetManifest:
        """Validate and construct a DatasetManifest from parsed JSON."""
        if not isinstance(raw, dict):
            raise ManifestValidationError("Manifest root must be a JSON object.")
        if raw.get("schema_version") != "1.0":
            raise ManifestValidationError("Unsupported manifest schema_version.")
        docs_raw = raw.get("documents")
        if not isinstance(docs_raw, list):
            raise ManifestValidationError("Manifest documents must be a list.")
        docs: list[ManifestDocument] = []
        seen_ids: set[str] = set()
        for entry in docs_raw:
            doc = ManifestDocument.from_dict(entry)
            if doc.doc_id in seen_ids:
                raise ManifestValidationError(f"Duplicate doc_id in manifest: {doc.doc_id}")
            seen_ids.add(doc.doc_id)
            docs.append(doc)
        return cls(schema_version="1.0", documents=docs)


@dataclass(frozen=True, slots=True)
class GoldAnnotations:
    """Loaded visual-inspection ground truth annotations."""

    schema_version: str
    pages: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> GoldAnnotations:
        """Load and validate gold annotations JSON."""
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> GoldAnnotations:
        """Validate structure of parsed annotations JSON."""
        if not isinstance(raw, dict) or raw.get("schema_version") != "1.0":
            raise ManifestValidationError("Invalid gold annotation schema_version.")
        pages = raw.get("pages", [])
        tables = raw.get("tables", [])
        if not isinstance(pages, list) or not isinstance(tables, list):
            raise ManifestValidationError("Annotations pages and tables must be lists.")
        for p in pages:
            if not DOC_ID_PATTERN.fullmatch(str(p.get("doc_id", ""))):
                raise ManifestValidationError("Invalid doc_id in annotated page.")
            if int(p.get("page_number", 0)) < 1:
                raise ManifestValidationError("Annotated page_number must be >= 1.")
            if p.get("layout_type") not in ALLOWED_LAYOUT_TYPES:
                raise ManifestValidationError("Invalid layout_type in annotated page.")
        for t in tables:
            if not DOC_ID_PATTERN.fullmatch(str(t.get("doc_id", ""))):
                raise ManifestValidationError("Invalid doc_id in annotated table.")
            if int(t.get("num_rows", 0)) < 1 or int(t.get("num_cols", 0)) < 1:
                raise ManifestValidationError("Annotated table dimensions must be >= 1.")
        return cls(schema_version="1.0", pages=pages, tables=tables)


@dataclass(frozen=True, slots=True)
class DatasetVerificationReport:
    """Summary of manifest, local PDF integrity, and corpus coverage checks."""

    ready: bool
    document_count: int
    total_pages: int
    max_single_document_pages: int
    categories_present: list[str]
    missing_categories: list[str]
    annotated_pages_count: int
    annotated_tables_count: int
    verified_files: dict[str, str] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)

    def to_summary_dict(self) -> dict[str, Any]:
        """Return sanitized JSON summary containing zero file paths or raw filenames."""
        return {
            "ready": self.ready,
            "document_count": self.document_count,
            "total_pages": self.total_pages,
            "max_single_document_pages": self.max_single_document_pages,
            "categories_present": list(self.categories_present),
            "missing_categories": list(self.missing_categories),
            "annotated_pages_count": self.annotated_pages_count,
            "annotated_tables_count": self.annotated_tables_count,
            "issues": list(self.issues),
        }


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of `path` using bounded chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def verify_dataset_files(
    manifest: DatasetManifest,
    data_dir: Path,
    *,
    annotations: GoldAnnotations | None = None,
    page_counter: Callable[[Path], int] | None = None,
) -> DatasetVerificationReport:
    """Verify local dataset integrity, SHA-256, page counts, and corpus targets."""
    issues: list[str] = []
    verified_files: dict[str, str] = {}
    root = data_dir.resolve()

    if not manifest.documents:
        issues.append("Manifest contains zero documents.")

    categories = {d.category for d in manifest.documents}
    missing_cats = sorted(ALLOWED_CATEGORIES - categories)
    if missing_cats:
        issues.append(f"Missing document categories: {', '.join(missing_cats)}.")

    total_pages = sum(d.page_count for d in manifest.documents)
    max_pages = max((d.page_count for d in manifest.documents), default=0)

    if len(manifest.documents) < TARGET_MIN_DOCS:
        issues.append(
            f"Corpus has {len(manifest.documents)} documents; target minimum is {TARGET_MIN_DOCS}."
        )
    if total_pages < TARGET_MIN_PAGES:
        issues.append(f"Corpus has {total_pages} pages; target minimum is {TARGET_MIN_PAGES}.")
    if max_pages < TARGET_MIN_SINGLE_DOC_PAGES:
        issues.append(
            f"Max single document is {max_pages} pages; 80-page performance gate requires >= "
            f"{TARGET_MIN_SINGLE_DOC_PAGES} pages."
        )

    for doc in manifest.documents:
        candidate = (root / doc.local_relpath).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            issues.append(f"{doc.doc_id}: resolved file path escapes data directory.")
            continue

        if not candidate.is_file():
            issues.append(f"{doc.doc_id}: source PDF file is missing locally.")
            continue

        actual_size = candidate.stat().st_size
        if actual_size != doc.file_size_bytes:
            issues.append(
                f"{doc.doc_id}: file size mismatch (expected {doc.file_size_bytes}, "
                f"actual {actual_size})."
            )
            continue

        actual_sha = compute_file_sha256(candidate)
        if actual_sha != doc.sha256:
            issues.append(f"{doc.doc_id}: SHA-256 mismatch.")
            continue

        if page_counter is not None:
            actual_pages = page_counter(candidate)
            if actual_pages != doc.page_count:
                issues.append(
                    f"{doc.doc_id}: page count mismatch (expected {doc.page_count}, "
                    f"actual {actual_pages})."
                )
                continue

        verified_files[doc.doc_id] = str(candidate)

    ann_pages = len(annotations.pages) if annotations is not None else 0
    ann_tables = len(annotations.tables) if annotations is not None else 0
    if ann_pages < TARGET_MIN_ANNOTATED_PAGES:
        issues.append(
            f"Gold annotations have {ann_pages} pages; target minimum is "
            f"{TARGET_MIN_ANNOTATED_PAGES}."
        )
    if ann_tables < TARGET_MIN_ANNOTATED_TABLES:
        issues.append(
            f"Gold annotations have {ann_tables} tables; target minimum is "
            f"{TARGET_MIN_ANNOTATED_TABLES}."
        )

    return DatasetVerificationReport(
        ready=len(issues) == 0,
        document_count=len(manifest.documents),
        total_pages=total_pages,
        max_single_document_pages=max_pages,
        categories_present=sorted(categories),
        missing_categories=missing_cats,
        annotated_pages_count=ann_pages,
        annotated_tables_count=ann_tables,
        verified_files=verified_files,
        issues=issues,
    )
