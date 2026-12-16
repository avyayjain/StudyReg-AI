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

        seen_pages: set[tuple[str, int]] = set()
        for p in pages:
            doc_id = str(p.get("doc_id", ""))
            if not DOC_ID_PATTERN.fullmatch(doc_id):
                raise ManifestValidationError("Invalid doc_id in annotated page.")
            raw_pno = p.get("page_number")
            if isinstance(raw_pno, bool) or not isinstance(raw_pno, int) or raw_pno < 1:
                raise ManifestValidationError("Annotated page_number must be an integer >= 1.")
            page_key = (doc_id, raw_pno)
            if page_key in seen_pages:
                raise ManifestValidationError(
                    f"Duplicate page annotation for {doc_id} page {raw_pno}."
                )
            seen_pages.add(page_key)
            if p.get("layout_type") not in ALLOWED_LAYOUT_TYPES:
                raise ManifestValidationError("Invalid layout_type in annotated page.")
            if "expected_blocks" in p:
                blocks = p.get("expected_blocks")
                if not isinstance(blocks, list):
                    raise ManifestValidationError("expected_blocks must be a list.")
                for blk in blocks:
                    if not isinstance(blk, dict) or not str(blk.get("text", "")).strip():
                        raise ManifestValidationError(
                            "Each expected_blocks entry must define non-empty text."
                        )

        seen_tables: set[tuple[str, int, str]] = set()
        for t in tables:
            doc_id = str(t.get("doc_id", ""))
            if not DOC_ID_PATTERN.fullmatch(doc_id):
                raise ManifestValidationError("Invalid doc_id in annotated table.")
            raw_pno = t.get("page_number")
            if isinstance(raw_pno, bool) or not isinstance(raw_pno, int) or raw_pno < 1:
                raise ManifestValidationError("Annotated table page_number must be >= 1.")
            table_id = t.get("table_id")
            if not isinstance(table_id, str) or not table_id.strip():
                raise ManifestValidationError(
                    f"Annotated table on {doc_id} page {raw_pno} requires non-empty table_id."
                )
            tbl_key = (doc_id, raw_pno, table_id.strip())
            if tbl_key in seen_tables:
                raise ManifestValidationError(
                    f"Duplicate annotated table identity {doc_id} page {raw_pno} ({table_id})."
                )
            seen_tables.add(tbl_key)

            num_rows = t.get("num_rows")
            num_cols = t.get("num_cols")
            if (
                isinstance(num_rows, bool)
                or not isinstance(num_rows, int)
                or num_rows < 1
                or isinstance(num_cols, bool)
                or not isinstance(num_cols, int)
                or num_cols < 1
            ):
                raise ManifestValidationError("Annotated table dimensions must be integers >= 1.")

            cells = t.get("cells")
            if not isinstance(cells, list) or not cells:
                raise ManifestValidationError("Annotated table must include non-empty cells list.")
            seen_coords: set[tuple[int, int]] = set()
            occupied_grid: set[tuple[int, int]] = set()
            for cell in cells:
                if not isinstance(cell, dict):
                    raise ManifestValidationError("Each annotated cell must be an object.")
                r = cell.get("row")
                c = cell.get("col")
                rs = cell.get("row_span", 1)
                cs = cell.get("col_span", 1)
                if (
                    isinstance(r, bool)
                    or not isinstance(r, int)
                    or isinstance(c, bool)
                    or not isinstance(c, int)
                    or r < 0
                    or c < 0
                    or r >= num_rows
                    or c >= num_cols
                ):
                    raise ManifestValidationError(
                        f"Cell coordinate ({r}, {c}) out of bounds for {num_rows}x{num_cols} table."
                    )
                if (
                    isinstance(rs, bool)
                    or not isinstance(rs, int)
                    or isinstance(cs, bool)
                    or not isinstance(cs, int)
                    or rs < 1
                    or cs < 1
                    or r + rs > num_rows
                    or c + cs > num_cols
                ):
                    raise ManifestValidationError(
                        f"Invalid cell span ({rs}, {cs}) at ({r}, {c}) in {num_rows}x{num_cols}."
                    )
                if (r, c) in seen_coords:
                    raise ManifestValidationError(
                        f"Duplicate cell coordinate ({r}, {c}) in table {table_id}."
                    )
                seen_coords.add((r, c))
                for rr in range(r, r + rs):
                    for cc in range(c, c + cs):
                        if (rr, cc) in occupied_grid:
                            raise ManifestValidationError(
                                f"Overlapping cell span at ({rr}, {cc}) in table {table_id}."
                            )
                        occupied_grid.add((rr, cc))

            for assoc in t.get("header_associations", []):
                ar = assoc.get("row")
                ac = assoc.get("col")
                if (
                    isinstance(ar, bool)
                    or not isinstance(ar, int)
                    or isinstance(ac, bool)
                    or not isinstance(ac, int)
                    or not (0 <= ar < num_rows and 0 <= ac < num_cols)
                ):
                    raise ManifestValidationError("header_associations coordinate out of bounds.")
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
    require_page_counter: bool = False,
) -> DatasetVerificationReport:
    """Verify local dataset integrity, SHA-256, independent page counts, and gold annotations."""
    issues: list[str] = []
    verified_files: dict[str, str] = {}
    verified_page_counts: dict[str, int] = {}
    root = data_dir.resolve()

    if not manifest.documents:
        issues.append("Manifest contains zero documents.")
    if page_counter is None and require_page_counter:
        issues.append("Independent PDF page_counter is required to verify source page counts.")

    categories = {d.category for d in manifest.documents}
    missing_cats = sorted(ALLOWED_CATEGORIES - categories)
    if missing_cats:
        issues.append(f"Missing document categories: {', '.join(missing_cats)}.")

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
            actual_pages = int(page_counter(candidate))
            verified_page_counts[doc.doc_id] = actual_pages
            if actual_pages != doc.page_count:
                issues.append(
                    f"{doc.doc_id}: page count mismatch (expected {doc.page_count}, "
                    f"actual {actual_pages})."
                )
                continue
        else:
            verified_page_counts[doc.doc_id] = doc.page_count

        verified_files[doc.doc_id] = str(candidate)

    effective_counts = [verified_page_counts.get(d.doc_id, 0) for d in manifest.documents]
    total_pages = sum(effective_counts)
    max_pages = max(effective_counts, default=0)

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

    manifest_by_id = {d.doc_id: d for d in manifest.documents}
    distinct_ann_pages: set[tuple[str, int]] = set()
    distinct_ann_tables: set[tuple[str, int, str]] = set()
    if annotations is not None:
        for p in annotations.pages:
            doc_id = str(p["doc_id"])
            pno = int(p["page_number"])
            distinct_ann_pages.add((doc_id, pno))
            if doc_id not in manifest_by_id:
                issues.append(f"Annotation page references unknown doc_id: {doc_id}.")
                continue
            max_doc_page = verified_page_counts.get(doc_id, manifest_by_id[doc_id].page_count)
            if pno > max_doc_page:
                issues.append(
                    f"Annotation page {doc_id} p.{pno} exceeds verified source pages "
                    f"({max_doc_page})."
                )

        for t in annotations.tables:
            doc_id = str(t["doc_id"])
            pno = int(t["page_number"])
            tid = str(t["table_id"])
            distinct_ann_tables.add((doc_id, pno, tid))
            if doc_id not in manifest_by_id:
                issues.append(f"Annotation table references unknown doc_id: {doc_id}.")
                continue
            max_doc_page = verified_page_counts.get(doc_id, manifest_by_id[doc_id].page_count)
            if pno > max_doc_page:
                issues.append(
                    f"Annotation table {doc_id} p.{pno} ({tid}) exceeds verified source pages "
                    f"({max_doc_page})."
                )

    ann_pages = len(distinct_ann_pages)
    ann_tables = len(distinct_ann_tables)
    if ann_pages < TARGET_MIN_ANNOTATED_PAGES:
        issues.append(
            f"Gold annotations have {ann_pages} distinct pages; target minimum is "
            f"{TARGET_MIN_ANNOTATED_PAGES}."
        )
    if ann_tables < TARGET_MIN_ANNOTATED_TABLES:
        issues.append(
            f"Gold annotations have {ann_tables} distinct tables; target minimum is "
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
