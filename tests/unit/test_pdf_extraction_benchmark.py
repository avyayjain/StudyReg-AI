"""Offline unit tests for the Phase 1E-A PDF extraction feasibility benchmark harness."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from scripts.benchmarks.pdf_extraction.adapters.common import (
    BoundingBox,
    DocumentExtractionResult,
    ExtractedFigure,
    ExtractedPage,
    ExtractedTable,
    TableCell,
    TextBlock,
)
from scripts.benchmarks.pdf_extraction.environment import (
    MIN_AVAILABLE_RAM_BYTES,
    PROJECT_BUDGET_BYTES,
    classify_license_text,
    collect_huggingface_model_licenses,
    evaluate_storage_preflight,
)
from scripts.benchmarks.pdf_extraction.manifest import (
    DatasetManifest,
    GoldAnnotations,
    ManifestValidationError,
    validate_safe_relpath,
    verify_dataset_files,
)
from scripts.benchmarks.pdf_extraction.metrics import (
    compute_block_recall_precision,
    compute_cer,
    compute_symbol_preservation,
    compute_wer,
    evaluate_adoption_gates,
    evaluate_backend_quality,
    evaluate_reading_order,
    evaluate_tables,
)

pytestmark = pytest.mark.unit


def _make_quality_summary(
    *,
    reading_order: float = 0.90,
    table_f1: float = 0.85,
    native_accuracy: float = 0.98,
    coverage_ratio: float = 1.0,
    failed_docs: list[str] | None = None,
    missing_pages: int = 0,
) -> dict[str, Any]:
    return {
        "page_coverage": {
            "total_source_pages": 80,
            "extracted_valid_pages": 80 if missing_pages == 0 else 80 - missing_pages,
            "coverage_ratio": coverage_ratio,
            "failed_documents": failed_docs or [],
            "missing_pages_count": missing_pages,
        },
        "text_extraction": {
            "scanned_cer": 0.04,
            "mean_wer": 1.0 - native_accuracy,
            "native_text_accuracy": native_accuracy,
            "block_recall": 0.95,
            "block_precision": 0.94,
            "symbol_preservation_ratio": 1.0,
        },
        "reading_order": {
            "overall_pairwise_accuracy": reading_order,
            "overall_correctly_ordered_pct": reading_order,
            "single_column_pairwise": reading_order,
            "multi_column_pairwise": reading_order,
            "missing_blocks": 0,
            "duplicated_blocks": 0,
        },
        "tables": {
            "detection_recall": 1.0,
            "row_col_count_accuracy": 1.0,
            "cell_precision": table_f1,
            "cell_recall": table_f1,
            "cell_f1": table_f1,
            "structure_exact_match_rate": 1.0,
            "merged_multiline_preservation": 1.0,
            "header_association_accuracy": 1.0,
            "table_count_evaluated": 3,
        },
        "figures": {
            "expected_count": 2,
            "detected_count": 2,
            "captions_expected": 2,
            "captions_matched": 2,
            "figures_with_ocr_text": 1,
        },
    }


def test_validate_safe_relpath_and_manifest_rejects_unsafe_paths(tmp_path: Path) -> None:
    """Manifest validation enforces opaque IDs and blocks path traversal or Windows paths."""
    assert validate_safe_relpath("pdfs/doc_01.pdf") == "pdfs/doc_01.pdf"

    for bad in ("", "/etc/passwd", "../secret.pdf", "pdfs/../secret.pdf", r"C:\docs\a.pdf"):
        with pytest.raises(ManifestValidationError):
            validate_safe_relpath(bad)

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "documents": [
                    {
                        "doc_id": "invalid_filename_leak.pdf",
                        "category": "digital_text",
                        "language": "de",
                        "page_count": 10,
                        "file_size_bytes": 1024,
                        "sha256": "a" * 64,
                        "local_relpath": "pdfs/a.pdf",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ManifestValidationError):
        DatasetManifest.load(manifest_path)


def test_verify_dataset_files_checks_sha256_page_count_and_sufficiency(tmp_path: Path) -> None:
    """Dataset verifier validates file hashes, page counts, categories, and 80-page target."""
    categories = [
        ("DOC-DE-01", "digital_text", "de", 80),
        ("DOC-DE-02", "scanned", "de", 5),
        ("DOC-EN-03", "mixed", "en", 5),
        ("DOC-DE-04", "table_heavy", "bilingual", 5),
        ("DOC-DE-05", "complex_layout", "de", 5),
    ]
    docs_entries: list[dict[str, Any]] = []
    for doc_id, cat, lang, pcount in categories:
        rel = f"pdfs/{doc_id.lower()}.pdf"
        fpath = tmp_path / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        payload = f"%PDF-1.4 simulated {doc_id}".encode()
        fpath.write_bytes(payload)
        docs_entries.append(
            {
                "doc_id": doc_id,
                "category": cat,
                "language": lang,
                "page_count": pcount,
                "file_size_bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "local_relpath": rel,
                "is_runtime_gate_80p": pcount >= 80,
            }
        )

    manifest = DatasetManifest.from_dict({"schema_version": "1.0", "documents": docs_entries})
    pages = [
        {
            "doc_id": "DOC-DE-01" if i < 16 else "DOC-DE-02",
            "page_number": (i % 16) + 1,
            "layout_type": "single_column",
            "reference_text": "§ 14 Abs. 2 Nr. 1",
            "expected_blocks": ["§ 14 Abs. 2 Nr. 1"],
            "expected_symbols": ["§", "Abs.", "Nr."],
        }
        for i in range(20)
    ]
    tables = [
        {
            "doc_id": "DOC-DE-04",
            "page_number": i + 1,
            "num_rows": 2,
            "num_cols": 2,
            "cells": [
                {"row": 0, "col": 0, "text": "Modul", "is_header": True},
                {"row": 0, "col": 1, "text": "ECTS", "is_header": True},
                {"row": 1, "col": 0, "text": "Mathematik", "is_header": False},
                {"row": 1, "col": 1, "text": "5,0", "is_header": False},
            ],
        }
        for i in range(3)
    ]
    annotations = GoldAnnotations.from_dict(
        {"schema_version": "1.0", "pages": pages, "tables": tables}
    )

    page_lookup = {f"{d['doc_id'].lower()}.pdf": d["page_count"] for d in docs_entries}
    report = verify_dataset_files(
        manifest,
        tmp_path,
        annotations=annotations,
        page_counter=lambda p: page_lookup[p.name],
    )
    assert report.ready is True
    assert report.total_pages == 100
    assert report.max_single_document_pages == 80
    summary_json = json.dumps(report.to_summary_dict())
    assert "pdfs/" not in summary_json

    # Tamper with file hash -> fails verification
    (tmp_path / "pdfs/doc-de-02.pdf").write_bytes(b"%PDF-1.4 tampered")
    bad_report = verify_dataset_files(
        manifest,
        tmp_path,
        annotations=annotations,
        page_counter=lambda p: page_lookup[p.name],
    )
    assert bad_report.ready is False
    assert any(
        "SHA-256 mismatch" in issue or "file size mismatch" in issue for issue in bad_report.issues
    )


def test_normalized_extraction_schema_roundtrip() -> None:
    """Normalized extraction records serialize and deserialize cleanly with invariants."""
    result = DocumentExtractionResult(
        doc_id="DOC-DE-01",
        backend="docling_cpu",
        source_page_count=1,
        conversion_seconds=1.25,
        pages=[
            ExtractedPage(
                page_number=1,
                text_source="native",
                blocks=[
                    TextBlock(
                        block_id="b1",
                        page_number=1,
                        order_index=0,
                        block_type="heading",
                        text="§ 7 Prüfungsleistungen",
                        bbox=BoundingBox(10.0, 20.0, 300.0, 40.0),
                        heading_level=1,
                        reading_column=1,
                    )
                ],
                tables=[
                    ExtractedTable(
                        table_id="t1",
                        page_number=1,
                        order_index=0,
                        num_rows=1,
                        num_cols=2,
                        cells=[
                            TableCell(row=0, col=0, text="Fach", is_header=True),
                            TableCell(row=0, col=1, text="Note 1,3", is_header=False),
                        ],
                    )
                ],
                figures=[
                    ExtractedFigure(
                        figure_id="f1",
                        page_number=1,
                        order_index=0,
                        caption="Abbildung 1: Studienverlaufsplan",
                        ocr_text="1. Semester",
                    )
                ],
            )
        ],
    )
    restored = DocumentExtractionResult.from_dict(result.to_dict())
    assert restored == result
    with pytest.raises(ValueError):
        BoundingBox(float("nan"), 0.0, 1.0, 1.0)


def test_text_symbol_and_reading_order_metrics() -> None:
    """Text CER/WER, legal symbols, and multi-column reading order evaluate accurately."""
    ref = "§ 12 Abs. 3 Nr. 2 Prüfungsordnung: Mindestnote 2,5 für Großprojekte."
    assert compute_cer(ref, ref) == 0.0
    assert compute_wer(ref, ref) == 0.0
    assert compute_cer("abcd", "abxd") == pytest.approx(0.25)
    assert compute_wer("one two three", "one two four") == pytest.approx(1 / 3)

    ratio, preserved, total = compute_symbol_preservation(
        ["§", "Abs.", "Nr.", "Prüfungsordnung", "Großprojekte", "2,5"],
        ref,
    )
    assert (ratio, preserved, total) == (1.0, 6, 6)

    rec, prec = compute_block_recall_precision(
        ["Left Top", "Left Bottom", "Right Top"],
        ["Left Top", "Right Top", "Left Bottom"],
    )
    assert (rec, prec) == (1.0, 1.0)

    # Interleaved multi-column error reduces pairwise accuracy and LIS percentage
    ro_bad = evaluate_reading_order(
        ["Left Top", "Left Bottom", "Right Top", "Right Bottom"],
        ["Left Top", "Right Top", "Left Bottom", "Right Bottom", "Left Top"],
    )
    assert ro_bad.pairwise_accuracy < 1.0
    assert ro_bad.correctly_ordered_pct == pytest.approx(0.75)
    assert ro_bad.duplicated_blocks == 1
    assert ro_bad.missing_blocks == 0


def test_table_fidelity_metrics_including_merged_headers_and_associations() -> None:
    """Table evaluator scores detection, cell F1, merged headers, and header associations."""
    gold_tables = [
        {
            "doc_id": "DOC-DE-04",
            "page_number": 1,
            "num_rows": 3,
            "num_cols": 2,
            "cells": [
                {
                    "row": 0,
                    "col": 0,
                    "text": "Studienabschnitt\nPflichtbereich",
                    "row_span": 1,
                    "col_span": 2,
                    "is_header": True,
                },
                {"row": 1, "col": 0, "text": "Modul", "is_header": True},
                {"row": 1, "col": 1, "text": "Credits", "is_header": True},
                {"row": 2, "col": 0, "text": "Data Engineering", "is_header": False},
                {"row": 2, "col": 1, "text": "6,0", "is_header": False},
            ],
            "header_associations": [
                {"row": 2, "col": 1, "header_text": "Credits", "value_text": "6,0"}
            ],
        }
    ]
    pred_doc = DocumentExtractionResult(
        doc_id="DOC-DE-04",
        backend="docling_cpu",
        source_page_count=1,
        conversion_seconds=0.5,
        pages=[
            ExtractedPage(
                page_number=1,
                text_source="native",
                tables=[
                    ExtractedTable(
                        table_id="t0",
                        page_number=1,
                        order_index=0,
                        num_rows=3,
                        num_cols=2,
                        cells=[
                            TableCell(
                                row=0,
                                col=0,
                                text="Studienabschnitt\nPflichtbereich",
                                row_span=1,
                                col_span=2,
                                is_header=True,
                            ),
                            TableCell(row=1, col=0, text="Modul", is_header=True),
                            TableCell(row=1, col=1, text="Credits", is_header=True),
                            TableCell(row=2, col=0, text="Data Engineering", is_header=False),
                            TableCell(row=2, col=1, text="6,0", is_header=False),
                        ],
                    )
                ],
            )
        ],
    )
    metrics = evaluate_tables(gold_tables, {"DOC-DE-04": pred_doc})
    assert metrics.detection_recall == 1.0
    assert metrics.row_col_count_accuracy == 1.0
    assert metrics.cell_f1 == 1.0
    assert metrics.structure_exact_match_rate == 1.0
    assert metrics.merged_multiline_preservation == 1.0
    assert metrics.header_association_accuracy == 1.0


def test_missing_pages_and_failed_documents_lower_coverage_ratio() -> None:
    """Dropped pages and failed document conversions must explicitly penalize page_coverage."""
    annotations = GoldAnnotations.from_dict(
        {
            "schema_version": "1.0",
            "pages": [
                {
                    "doc_id": "DOC-DE-01",
                    "page_number": 1,
                    "layout_type": "single_column",
                    "reference_text": "Hallo Welt",
                    "expected_blocks": [{"text": "Hallo Welt"}],
                }
            ],
            "tables": [],
        }
    )
    partial_doc = DocumentExtractionResult(
        doc_id="DOC-DE-01",
        backend="pymupdf",
        source_page_count=4,
        conversion_seconds=0.1,
        pages=[
            ExtractedPage(
                page_number=1,
                text_source="native",
                blocks=[TextBlock("b1", 1, 0, "paragraph", "Hallo Welt")],
            )
        ],
        failed_pages=[2, 4],
    )
    failed_doc = DocumentExtractionResult(
        doc_id="DOC-DE-02",
        backend="pymupdf",
        source_page_count=2,
        conversion_seconds=0.05,
        pages=[],
        error="CORRUPT_STREAM",
    )
    quality = evaluate_backend_quality(annotations, [partial_doc, failed_doc])
    cov = quality["page_coverage"]
    assert cov["coverage_ratio"] == pytest.approx(1 / 6)
    assert cov["failed_documents"] == ["DOC-DE-02"]
    assert cov["missing_pages_by_doc"]["DOC-DE-01"] == [2, 3, 4]
    assert cov["missing_pages_by_doc"]["DOC-DE-02"] == [1, 2]
    assert cov["missing_pages_count"] == 5


def test_license_classifier_and_hf_model_card_inspection(tmp_path: Path) -> None:
    """Classifier distinguishes BSD-with-bundled-notices, AGPL, MPL-2.0, UNKNOWN, and HF weights."""
    scipy_style_license = (
        "Copyright (c) 2001-2002 Enthought, Inc. Redistribution and use in source and binary "
        "forms... " + ("x" * 200) + " GNU Affero General Public License section 13 notice."
    )
    lic, status = classify_license_text(
        scipy_style_license, ["License :: OSI Approved :: BSD License"]
    )
    assert lic == "BSD License"
    assert status == "PERMISSIVE"

    assert classify_license_text("Dual Licensed - GNU AFFERO GPL 3.0", [])[1] == (
        "COPYLEFT_AGPL_FLAG_LEGAL_REVIEW"
    )
    assert classify_license_text("MPL-2.0", [])[1] == "WEAK_COPYLEFT_REVIEW"
    assert classify_license_text("UNKNOWN", [])[1] == "FLAG_LEGAL_REVIEW"
    assert classify_license_text("apache-2.0", [])[1] == "PERMISSIVE"
    assert classify_license_text("cdla-permissive-2.0", [])[1] == "PERMISSIVE"

    snap = tmp_path / "huggingface" / "hub" / "models--docling-project--heron" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "README.md").write_text("---\nlicense: apache-2.0\n---\n# Model", encoding="utf-8")
    models = collect_huggingface_model_licenses(tmp_path)
    assert models == [
        {
            "repo_id": "docling-project/heron",
            "revision": "abc",
            "license": "apache-2.0",
            "review_status": "PERMISSIVE",
        }
    ]


def test_storage_preflight_and_all_adoption_gate_decisions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Storage preflight and all 8 Docling adoption gates enforce thresholds without relaxation."""
    from scripts.benchmarks.pdf_extraction import environment as env_mod
    from scripts.benchmarks.pdf_extraction.environment import DiskSnapshot

    monkeypatch.setattr(
        env_mod,
        "inspect_disk_usage",
        lambda _p: DiskSnapshot(
            target_path=str(tmp_path),
            total_bytes=100 * 1024**3,
            used_bytes=95 * 1024**3,
            free_bytes=3 * 1024**3,
        ),
    )
    monkeypatch.setattr(env_mod, "measure_directory_size", lambda _p: 200 * 1024**2)

    blocked = evaluate_storage_preflight(
        repo_root=tmp_path,
        disk_target=tmp_path,
        estimated_benchmark_bytes=2 * 1024**3,
    )
    assert blocked.passed is False
    assert blocked.status == "BLOCKED_RESOURCE_PREFLIGHT"

    assert (
        evaluate_adoption_gates(
            preflight_passed=False,
            dataset_ready=False,
            baseline_quality=None,
            candidate_quality=None,
            candidate_runtime=None,
            candidate_resources=None,
            licensing_all_clear=None,
        ).recommendation
        == "BLOCKED_RESOURCE_PREFLIGHT"
    )

    assert (
        evaluate_adoption_gates(
            preflight_passed=True,
            dataset_ready=False,
            baseline_quality=None,
            candidate_quality=None,
            candidate_runtime=None,
            candidate_resources=None,
            licensing_all_clear=True,
        ).recommendation
        == "INCONCLUSIVE"
    )

    base_q = _make_quality_summary(reading_order=0.80, table_f1=0.70, native_accuracy=0.98)
    cand_q = _make_quality_summary(reading_order=0.86, table_f1=0.76, native_accuracy=0.97)
    good_rt = {"gate_80p_median_seconds": 120.0}
    good_res = {
        "min_system_avail_ram_bytes": MIN_AVAILABLE_RAM_BYTES + 1024**3,
        "total_project_plus_candidate_bytes": PROJECT_BUDGET_BYTES - 1024**3,
        "free_disk_after_bytes": 10 * 1024**3,
    }
    approved = evaluate_adoption_gates(
        preflight_passed=True,
        dataset_ready=True,
        baseline_quality=base_q,
        candidate_quality=cand_q,
        candidate_runtime=good_rt,
        candidate_resources=good_res,
        licensing_all_clear=True,
    )
    assert approved.recommendation == "DOCLING_APPROVED"
    assert all(g["passed"] for g in approved.gates.values())

    # Tight host RAM (< 4 GB remaining) rejects Docling even if quality improves
    low_ram_res = dict(good_res, min_system_avail_ram_bytes=2 * 1024**3)
    rejected_ram = evaluate_adoption_gates(
        preflight_passed=True,
        dataset_ready=True,
        baseline_quality=base_q,
        candidate_quality=cand_q,
        candidate_runtime=good_rt,
        candidate_resources=low_ram_res,
        licensing_all_clear=True,
    )
    assert rejected_ram.recommendation == "PYMUPDF_BASELINE_RETAINED"
    assert rejected_ram.gates["gate_6_ram_headroom_ge_4gb"]["passed"] is False

    # Slow 80-page median (> 180s) rejects Docling
    rejected_slow = evaluate_adoption_gates(
        preflight_passed=True,
        dataset_ready=True,
        baseline_quality=base_q,
        candidate_quality=cand_q,
        candidate_runtime={"gate_80p_median_seconds": 181.0},
        candidate_resources=good_res,
        licensing_all_clear=True,
    )
    assert rejected_slow.recommendation == "PYMUPDF_BASELINE_RETAINED"
    assert rejected_slow.gates["gate_5_runtime_80p_le_180s"]["passed"] is False
