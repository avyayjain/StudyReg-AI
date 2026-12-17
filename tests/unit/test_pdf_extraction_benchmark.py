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


def _valid_init_resources(**overrides: object) -> dict[str, object]:
    resources: dict[str, object] = {
        "peak_rss_bytes": 53_743_616,
        "peak_rss_mb": 51.25,
        "min_system_avail_ram_bytes": 2_933_612_544,
        "min_system_avail_ram_gb": 2.732,
        "peak_scratch_bytes": 0,
        "peak_vram_used_mb": 0,
        "cache_size_bytes": 530_085_553,
        "disk_after_free_bytes": 86_984_581_120,
        "disk_after_free_gb": 81.011,
    }
    resources.update(overrides)
    return resources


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
            "expected_blocks": [{"block_id": "b1", "text": "§ 14 Abs. 2 Nr. 1"}],
            "expected_symbols": ["§", "Abs.", "Nr."],
        }
        for i in range(20)
    ]
    tables = [
        {
            "doc_id": "DOC-DE-04",
            "page_number": i + 1,
            "table_id": f"tbl-{i}",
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
    good_rt = {
        "init_seconds": 15.0,
        "gate_80p_conversion_median_seconds": 100.0,
        "gate_80p_cold_conversion_seconds": 105.0,
        "gate_80p_warm_conversion_median_seconds": 98.0,
        "gate_80p_cold_end_to_end_seconds": 120.0,
        "gate_80p_warm_end_to_end_seconds": 113.0,
    }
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

    # Slow 80-page runtime (> 180s) rejects Docling
    rejected_slow = evaluate_adoption_gates(
        preflight_passed=True,
        dataset_ready=True,
        baseline_quality=base_q,
        candidate_quality=cand_q,
        candidate_runtime={
            "init_seconds": 30.0,
            "gate_80p_cold_conversion_seconds": 160.0,
            "gate_80p_warm_conversion_median_seconds": 160.0,
        },
        candidate_resources=good_res,
        licensing_all_clear=True,
    )
    assert rejected_slow.recommendation == "PYMUPDF_BASELINE_RETAINED"
    assert rejected_slow.gates["gate_5_runtime_80p_le_180s"]["passed"] is False


def test_no_local_path_disclosure_in_sanitized_outputs_and_committed_reports() -> None:
    """Serialization guards block Windows profile, drive-rooted, and file:// URI disclosures."""
    from scripts.benchmarks.pdf_extraction.environment import (
        DiskSnapshot,
        TesseractInfo,
        assert_no_local_path_disclosure,
    )

    disk_dict = DiskSnapshot("C:\\Users\\alice\\repo", 100, 40, 60).to_dict()
    assert "target_path" not in disk_dict
    tess_dict = TesseractInfo(
        found=True,
        executable="C:\\Program Files\\Tesseract-OCR\\tesseract.exe",
        tessdata_dir="C:\\Program Files\\Tesseract-OCR\\tessdata",
        version="5.4",
        languages=["eng"],
        has_eng=True,
    ).to_dict()
    assert "executable" not in tess_dict
    assert "tessdata_dir" not in tess_dict

    for leaked in (
        {"python_executable": r"C:\Users\alice\.venv\Scripts\python.exe"},
        {"path": r"D:\studyreg\data\doc.pdf"},
        {"link": "file:///C:/Users/alice/docs/report.md"},
    ):
        with pytest.raises(ValueError):
            assert_no_local_path_disclosure(leaked)

    repo_root = Path(__file__).resolve().parents[2]
    results_json = json.loads(
        (repo_root / "docs" / "benchmarks" / "benchmark_results.json").read_text(encoding="utf-8")
    )
    assert_no_local_path_disclosure(results_json)
    md_text = (repo_root / "docs" / "benchmarks" / "PDF_EXTRACTION_BENCHMARK.md").read_text(
        encoding="utf-8"
    )
    assert_no_local_path_disclosure(md_text)


def test_preflight_refresh_preserves_and_replaces_backend_init_evidence(tmp_path: Path) -> None:
    """A refresh preserves init-only evidence only until a valid new init run replaces it."""
    from scripts.benchmarks.pdf_extraction import run_benchmark

    old_pymupdf = {
        "backend": "pymupdf",
        "mode": "init-only",
        "init_seconds": 0.1068,
        "resources": _valid_init_resources(
            peak_rss_bytes=53743616,
            peak_rss_mb=51.25,
        ),
    }
    old_docling = {
        "backend": "docling",
        "mode": "init-only",
        "init_seconds": 19.0846,
        "resources": _valid_init_resources(
            peak_rss_bytes=1085644800,
            peak_rss_mb=1035.35,
            min_system_avail_ram_bytes=2150838272,
            min_system_avail_ram_gb=2.003,
        ),
    }
    report_path = tmp_path / "benchmark_results.json"
    report_path.write_text(
        json.dumps(
            {
                "baseline_pymupdf_tesseract": {
                    "status": "INIT_MEASURED_CORPUS_NOT_RUN",
                    "runtime_and_resources": old_pymupdf,
                    "quality_metrics": None,
                },
                "candidate_docling_cpu": {
                    "status": "INIT_MEASURED_CORPUS_NOT_RUN",
                    "runtime_and_resources": old_docling,
                    "quality_metrics": None,
                },
            }
        ),
        encoding="utf-8",
    )

    preserved_pymupdf = run_benchmark._load_existing_init_evidence(
        report_path,
        report_key="baseline_pymupdf_tesseract",
        backend="pymupdf",
    )
    preserved_docling = run_benchmark._load_existing_init_evidence(
        report_path,
        report_key="candidate_docling_cpu",
        backend="docling",
    )
    assert preserved_pymupdf == old_pymupdf
    assert preserved_docling == old_docling

    new_pymupdf = {
        "backend": "pymupdf",
        "mode": "init-only",
        "init_seconds": 0.2501,
        "resources": _valid_init_resources(peak_rss_bytes=60000000),
    }
    assert run_benchmark._valid_init_measurement(new_pymupdf, backend="pymupdf") == new_pymupdf
    assert (
        run_benchmark._valid_init_measurement(
            {"backend": "docling", "mode": "init-only", "init_seconds": 1.0, "resources": {}},
            backend="pymupdf",
        )
        is None
    )

    invalid_payloads = (
        {**new_pymupdf, "init_seconds": -0.1},
        {**new_pymupdf, "init_seconds": 10**400},
        {**new_pymupdf, "init_seconds": float("nan")},
        {**new_pymupdf, "init_seconds": float("inf")},
        {**new_pymupdf, "init_seconds": float("-inf")},
        {**new_pymupdf, "init_seconds": True},
        {**new_pymupdf, "resources": {}},
        {**new_pymupdf, "resources": {"peak_rss_bytes": 0}},
        {**new_pymupdf, "resources": _valid_init_resources(peak_rss_bytes=-1)},
        {**new_pymupdf, "resources": _valid_init_resources(peak_rss_mb=float("nan"))},
        {**new_pymupdf, "resources": _valid_init_resources(peak_rss_mb=10**400)},
        {**new_pymupdf, "resources": _valid_init_resources(min_system_avail_ram_gb=10**400)},
        {**new_pymupdf, "resources": _valid_init_resources(peak_scratch_bytes=True)},
        {**new_pymupdf, "resources": _valid_init_resources(cache_size_bytes=-1)},
        {**new_pymupdf, "resources": _valid_init_resources(disk_after_free_bytes="unknown")},
        {**new_pymupdf, "resources": _valid_init_resources(min_system_avail_ram_bytes=None)},
    )
    for invalid_payload in invalid_payloads:
        assert run_benchmark._valid_init_measurement(invalid_payload, backend="pymupdf") is None

    fallback = run_benchmark._resolve_init_measurement(
        new_payload={
            **new_pymupdf,
            "init_seconds": -1.0,
        },
        existing_payload=old_pymupdf,
        backend="pymupdf",
    )
    assert fallback == old_pymupdf

    replacement = run_benchmark._resolve_init_measurement(
        new_payload=new_pymupdf,
        existing_payload=old_pymupdf,
        backend="pymupdf",
    )
    assert replacement == new_pymupdf

    no_measurement = run_benchmark._resolve_init_measurement(
        new_payload={**new_pymupdf, "init_seconds": 10**400},
        existing_payload={**old_pymupdf, "init_seconds": float("inf")},
        backend="pymupdf",
    )
    assert no_measurement is None
    assert (
        run_benchmark._valid_init_measurement(
            {"backend": "pymupdf", "mode": "benchmark", "init_seconds": 0.2, "resources": {}},
            backend="pymupdf",
        )
        is None
    )
    assert (
        run_benchmark._valid_init_measurement(
            {"backend": "pymupdf", "mode": "init-only", "init_seconds": None, "resources": {}},
            backend="pymupdf",
        )
        is None
    )


def test_unrun_backend_receives_no_fabricated_runtime_or_quality(tmp_path: Path) -> None:
    """An existing report with NOT_RUN backend blocks cannot become initialization evidence."""
    from scripts.benchmarks.pdf_extraction import run_benchmark

    report_path = tmp_path / "benchmark_results.json"
    report_path.write_text(
        json.dumps(
            {
                "baseline_pymupdf_tesseract": {
                    "status": "NOT_RUN",
                    "runtime_and_resources": None,
                    "quality_metrics": None,
                },
                "candidate_docling_cpu": {
                    "status": "NOT_RUN",
                    "runtime_and_resources": None,
                    "quality_metrics": None,
                },
            }
        ),
        encoding="utf-8",
    )
    assert (
        run_benchmark._load_existing_init_evidence(
            report_path,
            report_key="baseline_pymupdf_tesseract",
            backend="pymupdf",
        )
        is None
    )
    assert (
        run_benchmark._load_existing_init_evidence(
            report_path,
            report_key="candidate_docling_cpu",
            backend="docling",
        )
        is None
    )


def test_invalid_existing_and_cross_backend_evidence_is_rejected(tmp_path: Path) -> None:
    """Malformed or wrong-backend historical evidence is never preserved."""
    from scripts.benchmarks.pdf_extraction import run_benchmark

    report_path = tmp_path / "benchmark_results.json"
    report_path.write_text(
        json.dumps(
            {
                "baseline_pymupdf_tesseract": {
                    "status": "INIT_MEASURED_CORPUS_NOT_RUN",
                    "runtime_and_resources": {
                        "backend": "docling",
                        "mode": "init-only",
                        "init_seconds": 19.0846,
                        "resources": _valid_init_resources(),
                    },
                    "quality_metrics": None,
                },
                "candidate_docling_cpu": {
                    "status": "INIT_MEASURED_CORPUS_NOT_RUN",
                    "runtime_and_resources": {
                        "backend": "docling",
                        "mode": "init-only",
                        "init_seconds": -1.0,
                        "resources": _valid_init_resources(),
                    },
                    "quality_metrics": None,
                },
            }
        ),
        encoding="utf-8",
    )
    assert (
        run_benchmark._load_existing_init_evidence(
            report_path,
            report_key="baseline_pymupdf_tesseract",
            backend="pymupdf",
        )
        is None
    )
    assert (
        run_benchmark._load_existing_init_evidence(
            report_path,
            report_key="candidate_docling_cpu",
            backend="docling",
        )
        is None
    )


def test_restored_initialization_report_values(tmp_path: Path) -> None:
    """Committed initialization-only JSON retains exact backend-specific values."""
    repo_root = Path(__file__).resolve().parents[2]
    results_json = json.loads(
        (repo_root / "docs" / "benchmarks" / "benchmark_results.json").read_text(encoding="utf-8")
    )
    pymupdf = results_json["baseline_pymupdf_tesseract"]
    docling = results_json["candidate_docling_cpu"]
    assert pymupdf["status"] == "INIT_MEASURED_CORPUS_NOT_RUN"
    assert pymupdf["quality_metrics"] is None
    assert pymupdf["runtime_and_resources"]["init_seconds"] == 0.1068
    assert pymupdf["runtime_and_resources"]["resources"]["peak_rss_bytes"] == 53743616
    assert pymupdf["runtime_and_resources"]["resources"]["min_system_avail_ram_bytes"] == 2933612544
    assert pymupdf["runtime_and_resources"]["resources"]["peak_scratch_bytes"] == 0
    assert pymupdf["runtime_and_resources"]["resources"]["peak_vram_used_mb"] == 0
    assert pymupdf["runtime_and_resources"]["resources"]["cache_size_bytes"] == 530085553
    assert docling["status"] == "INIT_MEASURED_CORPUS_NOT_RUN"
    assert docling["quality_metrics"] is None
    assert docling["runtime_and_resources"]["init_seconds"] == 19.0846
    assert docling["runtime_and_resources"]["resources"]["peak_rss_bytes"] == 1085644800
    assert docling["runtime_and_resources"]["resources"]["min_system_avail_ram_bytes"] == 2150838272
    assert docling["runtime_and_resources"]["resources"]["peak_scratch_bytes"] == 0
    assert docling["runtime_and_resources"]["resources"]["peak_vram_used_mb"] == 0
    assert docling["runtime_and_resources"]["resources"]["cache_size_bytes"] == 530085553
    assert results_json["gate_decision"]["recommendation"] == "INCONCLUSIVE"


def test_independent_page_count_mismatch_and_annotation_integrity(tmp_path: Path) -> None:
    """Manifest vs actual page mismatches, duplicate/unknown/out-of-range annotations fail."""
    pdf_path = tmp_path / "pdfs" / "doc-de-01.pdf"
    pdf_path.parent.mkdir(parents=True)
    payload = b"%PDF-1.4 sample"
    pdf_path.write_bytes(payload)

    manifest = DatasetManifest.from_dict(
        {
            "schema_version": "1.0",
            "documents": [
                {
                    "doc_id": "DOC-DE-01",
                    "category": "digital_text",
                    "language": "de",
                    "page_count": 10,
                    "file_size_bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "local_relpath": "pdfs/doc-de-01.pdf",
                }
            ],
        }
    )

    # Actual count higher than manifest (12 vs 10)
    rep_low_manifest = verify_dataset_files(manifest, tmp_path, page_counter=lambda _p: 12)
    assert rep_low_manifest.ready is False
    assert any("page count mismatch (expected 10, actual 12)" in i for i in rep_low_manifest.issues)

    # Actual count lower than manifest (6 vs 10)
    rep_high_manifest = verify_dataset_files(manifest, tmp_path, page_counter=lambda _p: 6)
    assert rep_high_manifest.ready is False
    assert any("page count mismatch (expected 10, actual 6)" in i for i in rep_high_manifest.issues)

    # Duplicate annotated page rejected
    with pytest.raises(ManifestValidationError):
        GoldAnnotations.from_dict(
            {
                "schema_version": "1.0",
                "pages": [
                    {"doc_id": "DOC-DE-01", "page_number": 1, "layout_type": "single_column"},
                    {"doc_id": "DOC-DE-01", "page_number": 1, "layout_type": "single_column"},
                ],
                "tables": [],
            }
        )

    # Duplicate table identity rejected
    with pytest.raises(ManifestValidationError):
        GoldAnnotations.from_dict(
            {
                "schema_version": "1.0",
                "pages": [],
                "tables": [
                    {
                        "doc_id": "DOC-DE-01",
                        "page_number": 1,
                        "table_id": "t1",
                        "num_rows": 1,
                        "num_cols": 1,
                        "cells": [{"row": 0, "col": 0, "text": "A"}],
                    },
                    {
                        "doc_id": "DOC-DE-01",
                        "page_number": 1,
                        "table_id": "t1",
                        "num_rows": 1,
                        "num_cols": 1,
                        "cells": [{"row": 0, "col": 0, "text": "B"}],
                    },
                ],
            }
        )

    # Duplicate cell coordinates and out-of-bounds spans rejected
    with pytest.raises(ManifestValidationError):
        GoldAnnotations.from_dict(
            {
                "schema_version": "1.0",
                "pages": [],
                "tables": [
                    {
                        "doc_id": "DOC-DE-01",
                        "page_number": 1,
                        "table_id": "t1",
                        "num_rows": 1,
                        "num_cols": 2,
                        "cells": [
                            {"row": 0, "col": 0, "col_span": 2, "text": "Merged"},
                            {"row": 0, "col": 1, "text": "Overlap"},
                        ],
                    }
                ],
            }
        )

    # Unknown doc_id and out-of-range page rejected by cross-verification
    bad_ann = GoldAnnotations.from_dict(
        {
            "schema_version": "1.0",
            "pages": [
                {"doc_id": "DOC-XX-99", "page_number": 1, "layout_type": "single_column"},
                {"doc_id": "DOC-DE-01", "page_number": 9, "layout_type": "single_column"},
            ],
            "tables": [],
        }
    )
    rep_cross = verify_dataset_files(
        manifest, tmp_path, annotations=bad_ann, page_counter=lambda _p: 6
    )
    assert rep_cross.ready is False
    assert any("unknown doc_id: DOC-XX-99" in i for i in rep_cross.issues)
    assert any("exceeds verified source pages (6)" in i for i in rep_cross.issues)


def test_docling_adapter_coverage_provenance_failure_and_ocr_attribution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Docling adapter enforces independent page counts, prov/partial checks, and OCR flags."""
    import sys
    import types

    class _Status:
        SUCCESS = "SUCCESS"
        PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
        FAILURE = "FAILURE"

    class _TextItem:
        def __init__(self, text: str, prov: list[Any], label: str = "paragraph") -> None:
            self.text = text
            self.prov = prov
            self.label = label

    class _SectionHeaderItem(_TextItem):
        level = 1

    class _TableItem:
        pass

    class _PictureItem:
        pass

    fake_docling = types.ModuleType("docling")
    fake_datamodel = types.ModuleType("docling.datamodel")
    fake_base_models = types.ModuleType("docling.datamodel.base_models")
    fake_base_models.ConversionStatus = _Status
    fake_docling_core = types.ModuleType("docling_core")
    fake_dc_types = types.ModuleType("docling_core.types")
    fake_dc_doc = types.ModuleType("docling_core.types.doc")
    fake_dc_doc.PictureItem = _PictureItem
    fake_dc_doc.SectionHeaderItem = _SectionHeaderItem
    fake_dc_doc.TableItem = _TableItem
    fake_dc_doc.TextItem = _TextItem

    for name, mod in (
        ("docling", fake_docling),
        ("docling.datamodel", fake_datamodel),
        ("docling.datamodel.base_models", fake_base_models),
        ("docling_core", fake_docling_core),
        ("docling_core.types", fake_dc_types),
        ("docling_core.types.doc", fake_dc_doc),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    from scripts.benchmarks.pdf_extraction.adapters.docling_adapter import DoclingBenchmarkAdapter

    class _Prov:
        def __init__(self, page_no: int | None) -> None:
            self.page_no = page_no
            self.bbox = None

    class _Cell:
        def __init__(self, from_ocr: bool | None) -> None:
            self.from_ocr = from_ocr

    class _Parsed:
        def __init__(self, cells: list[Any]) -> None:
            self.textline_cells = cells
            self.word_cells = []
            self.char_cells = []

    class _PageObj:
        def __init__(
            self, page_no: int, *, cells: list[Any] | None = None, is_valid: bool = True
        ) -> None:
            self.page_no = page_no
            self.parsed_page = _Parsed(cells) if cells is not None else None
            self.is_valid = is_valid

    class _FakeDoc:
        def __init__(self, n: int, items: list[Any]) -> None:
            self._n = n
            self._items = items
            self.pages = {}

        def num_pages(self) -> int:
            return self._n

        def iterate_items(self) -> list[tuple[Any, int]]:
            return [(it, 0) for it in self._items]

    class _ConvRes:
        def __init__(
            self, status: str, doc: Any, pages: list[Any], errors: list[Any] | None = None
        ) -> None:
            self.status = status
            self.document = doc
            self.pages = pages
            self.errors = errors or []

    class _FakeConverter:
        def __init__(self, outcome: Any) -> None:
            self._outcome = outcome

        def convert(self, _path: str, raises_on_error: bool = False) -> Any:
            return self._outcome

    pdf_file = tmp_path / "sample.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 dummy")
    from scripts.benchmarks.pdf_extraction.environment import TesseractInfo

    adapter = DoclingBenchmarkAdapter()
    adapter._tess_info = TesseractInfo(
        found=True,
        languages=["deu", "eng"],
        has_deu=True,
        has_eng=True,
    )

    # 1. Docling reports 2 pages on 4-page PDF + missing prov + native/scanned/unknown OCR
    doc_partial_pages = _FakeDoc(
        2,
        [
            _TextItem("Native page text", [_Prov(1)]),
            _TextItem("Scanned page text", [_Prov(2)]),
            _TextItem("Missing prov must not jump to p1", []),
            _TextItem("Out of range page", [_Prov(9)]),
        ],
    )
    adapter._converter = _FakeConverter(
        _ConvRes(
            _Status.SUCCESS,
            doc_partial_pages,
            [
                _PageObj(0, cells=[_Cell(False)]),  # page 1 -> native
                _PageObj(1, cells=[_Cell(True)]),  # page 2 -> OCR
            ],
        )
    )
    res_fewer = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=4
    )
    assert res_fewer.source_page_count == 4
    assert res_fewer.missing_pages == [3, 4]
    assert res_fewer.page_coverage_ratio == pytest.approx(0.5)
    assert res_fewer.pages[0].ocr_used is False
    assert res_fewer.pages[1].ocr_used is True
    assert "Missing prov" not in res_fewer.pages[0].full_text()
    assert res_fewer.extra_metadata["missing_provenance_items"] == 1
    assert res_fewer.extra_metadata["out_of_range_provenance_items"] == 1

    # 2. Unknown OCR attribution (no parsed cells) -> ocr_used is None
    adapter._converter = _FakeConverter(
        _ConvRes(
            _Status.SUCCESS,
            _FakeDoc(1, [_TextItem("Text", [_Prov(1)])]),
            [_PageObj(0, cells=None)],
        )
    )
    res_unknown_ocr = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=1
    )
    assert res_unknown_ocr.page_coverage_ratio == 1.0
    assert res_unknown_ocr.pages[0].ocr_used is None

    # 3. PARTIAL_SUCCESS must never silently achieve 100% coverage
    adapter._converter = _FakeConverter(
        _ConvRes(
            _Status.PARTIAL_SUCCESS,
            _FakeDoc(2, [_TextItem("Ok", [_Prov(1)])]),
            [_PageObj(0, cells=[_Cell(False)]), _PageObj(1, cells=[_Cell(False)], is_valid=False)],
        )
    )
    res_partial = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=2
    )
    assert res_partial.failed_pages == [2]
    assert res_partial.page_coverage_ratio == pytest.approx(0.5)

    # 4. Full conversion failure preserves actual source_page_count and gives 0% coverage
    adapter._converter = _FakeConverter(_ConvRes(_Status.FAILURE, None, []))
    res_fail = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=5
    )
    assert res_fail.source_page_count == 5
    assert res_fail.page_coverage_ratio == 0.0
    assert res_fail.failed_pages == [1, 2, 3, 4, 5]

    # 5. Source 10 pages, Docling num_pages()=10 WITHOUT page map or doc.pages -> NOT 100%
    adapter._converter = _FakeConverter(_ConvRes(_Status.SUCCESS, _FakeDoc(10, []), []))
    res_no_evidence = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=10
    )
    assert res_no_evidence.source_page_count == 10
    assert res_no_evidence.page_coverage_ratio == 0.0
    assert len(res_no_evidence.missing_pages) == 10

    # 6. Source 10 pages, valid page map covers 8 -> 80% coverage
    adapter._converter = _FakeConverter(
        _ConvRes(
            _Status.SUCCESS,
            _FakeDoc(10, [_TextItem("P1", [_Prov(1)])]),
            [_PageObj(i, cells=[_Cell(False)]) for i in range(8)],
        )
    )
    res_80pct = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=10
    )
    assert res_80pct.page_coverage_ratio == pytest.approx(0.8)
    assert res_80pct.missing_pages == [9, 10]

    # 7. Source 10 pages, valid page map covers all 10 cleanly -> 100% coverage
    adapter._converter = _FakeConverter(
        _ConvRes(
            _Status.SUCCESS,
            _FakeDoc(10, []),
            [_PageObj(i, cells=[_Cell(False)]) for i in range(10)],
        )
    )
    res_100pct = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=10
    )
    assert res_100pct.page_coverage_ratio == 1.0
    assert res_100pct.missing_pages == []

    # 8. Source 10 pages, page 5 invalid -> failed/missing, 90% coverage
    adapter._converter = _FakeConverter(
        _ConvRes(
            _Status.PARTIAL_SUCCESS,
            _FakeDoc(10, []),
            [_PageObj(i, cells=[_Cell(False)], is_valid=(i != 4)) for i in range(10)],
        )
    )
    res_invalid_p5 = adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=pdf_file, expected_source_page_count=10
    )
    assert res_invalid_p5.failed_pages == [5]
    assert 5 in res_invalid_p5.missing_pages
    assert res_invalid_p5.page_coverage_ratio == pytest.approx(0.9)


def test_reading_order_omission_penalty_and_gate_rejection() -> None:
    """Missing expected blocks penalize pairwise ordering over N*(N-1)/2; duplicates cannot help."""
    exp = ["B1", "B2", "B3", "B4", "B5", "B6"]

    # Only 2 of 6 blocks extracted in original order -> 1 / 15 = 0.0667 (not 1.0!)
    ro_2_of_6 = evaluate_reading_order(exp, ["B1", "B2"])
    assert ro_2_of_6.missing_blocks == 4
    assert ro_2_of_6.concordant_pairs == 1
    assert ro_2_of_6.total_expected_pairs == 15
    assert ro_2_of_6.pairwise_accuracy == pytest.approx(1 / 15)

    # Half of expected blocks missing (2 of 4 -> 1 / 6)
    ro_half = evaluate_reading_order(["A", "B", "C", "D"], ["A", "C"])
    assert ro_half.pairwise_accuracy == pytest.approx(1 / 6)

    # All blocks present, reversed -> 0.0
    ro_rev = evaluate_reading_order(["A", "B", "C", "D"], ["D", "C", "B", "A"])
    assert ro_rev.pairwise_accuracy == 0.0
    assert ro_rev.missing_blocks == 0

    # Duplicate blocks returned cannot fill missing slots or lift reversed order
    ro_dup = evaluate_reading_order(["A", "B", "C"], ["B", "A", "A"])
    assert ro_dup.duplicated_blocks == 1
    assert ro_dup.missing_blocks == 1
    assert ro_dup.pairwise_accuracy == 0.0

    # Complete, correctly ordered -> 1.0
    ro_ok = evaluate_reading_order(exp, exp)
    assert ro_ok.pairwise_accuracy == 1.0
    assert ro_ok.correctly_ordered_pct == 1.0

    # Omission-heavy candidate must fail Gate 1 vs complete baseline
    base_q = _make_quality_summary(reading_order=0.80, table_f1=0.70, native_accuracy=0.98)
    cand_q = _make_quality_summary(
        reading_order=ro_half.pairwise_accuracy, table_f1=0.80, native_accuracy=0.98
    )
    res = evaluate_adoption_gates(
        preflight_passed=True,
        dataset_ready=True,
        baseline_quality=base_q,
        candidate_quality=cand_q,
        candidate_runtime={
            "init_seconds": 10.0,
            "gate_80p_cold_conversion_seconds": 50.0,
            "gate_80p_warm_conversion_median_seconds": 45.0,
        },
        candidate_resources={
            "min_system_avail_ram_bytes": MIN_AVAILABLE_RAM_BYTES + 1024**3,
            "total_project_plus_candidate_bytes": PROJECT_BUDGET_BYTES - 1024**3,
            "free_disk_after_bytes": 10 * 1024**3,
        },
        licensing_all_clear=True,
    )
    assert res.gates["gate_1_reading_order_improvement_5pp"]["passed"] is False


def test_table_f1_penalizes_unmatched_duplicate_and_extra_predicted_tables() -> None:
    """Unmatched/duplicate predicted tables and extra cells reduce detection_precision/F1."""
    gold_one = [
        {
            "doc_id": "DOC-DE-04",
            "page_number": 1,
            "table_id": "g1",
            "num_rows": 1,
            "num_cols": 2,
            "cells": [
                {"row": 0, "col": 0, "text": "Modul"},
                {"row": 0, "col": 1, "text": "ECTS"},
            ],
        }
    ]
    exact_tbl = ExtractedTable(
        table_id="p1",
        page_number=1,
        order_index=0,
        num_rows=1,
        num_cols=2,
        cells=[TableCell(0, 0, "Modul"), TableCell(0, 1, "ECTS")],
    )
    unrelated_tbl = ExtractedTable(
        table_id="p_extra",
        page_number=1,
        order_index=1,
        num_rows=2,
        num_cols=2,
        cells=[
            TableCell(0, 0, "X1"),
            TableCell(0, 1, "X2"),
            TableCell(1, 0, "X3"),
            TableCell(1, 1, "X4"),
        ],
    )

    # Exact structural match
    res_exact = evaluate_tables(
        gold_one,
        {
            "DOC-DE-04": DocumentExtractionResult(
                "DOC-DE-04", "docling", 1, pages=[ExtractedPage(1, "native", tables=[exact_tbl])]
            )
        },
    )
    assert res_exact.detection_recall == 1.0
    assert res_exact.detection_precision == 1.0
    assert res_exact.cell_f1 == 1.0
    assert res_exact.false_positive_tables == 0

    # One correct gold/predicted + unrelated extra predicted table -> FP cells penalize precision/F1
    res_fp = evaluate_tables(
        gold_one,
        {
            "DOC-DE-04": DocumentExtractionResult(
                "DOC-DE-04",
                "docling",
                1,
                pages=[ExtractedPage(1, "native", tables=[exact_tbl, unrelated_tbl])],
            )
        },
    )
    assert res_fp.false_positive_tables == 1
    assert res_fp.unmatched_predicted_cells == 4
    assert res_fp.detection_precision == pytest.approx(0.5)
    assert res_fp.cell_precision == pytest.approx(2 / 6)
    assert res_fp.cell_f1 < 0.6

    # Two gold tables and one predicted table -> recall 0.5
    gold_two = gold_one + [
        {
            "doc_id": "DOC-DE-04",
            "page_number": 1,
            "table_id": "g2",
            "num_rows": 1,
            "num_cols": 2,
            "cells": [
                {"row": 0, "col": 0, "text": "Note"},
                {"row": 0, "col": 1, "text": "1,0"},
            ],
        }
    ]
    res_missing = evaluate_tables(
        gold_two,
        {
            "DOC-DE-04": DocumentExtractionResult(
                "DOC-DE-04", "docling", 1, pages=[ExtractedPage(1, "native", tables=[exact_tbl])]
            )
        },
    )
    assert res_missing.detection_recall == pytest.approx(0.5)
    assert res_missing.cell_recall == pytest.approx(0.5)

    # Duplicate predicted tables matching the same gold table -> second counts as FP
    res_dup = evaluate_tables(
        gold_one,
        {
            "DOC-DE-04": DocumentExtractionResult(
                "DOC-DE-04",
                "docling",
                1,
                pages=[ExtractedPage(1, "native", tables=[exact_tbl, exact_tbl])],
            )
        },
    )
    assert res_dup.false_positive_tables == 1
    assert res_dup.unmatched_predicted_cells == 2
    assert res_dup.cell_precision == pytest.approx(0.5)

    # Extra cells inside matched table reduce precision
    extra_cell_tbl = ExtractedTable(
        table_id="p1",
        page_number=1,
        order_index=0,
        num_rows=1,
        num_cols=3,
        cells=[TableCell(0, 0, "Modul"), TableCell(0, 1, "ECTS"), TableCell(0, 2, "Extra")],
    )
    res_extra_cell = evaluate_tables(
        gold_one,
        {
            "DOC-DE-04": DocumentExtractionResult(
                "DOC-DE-04",
                "docling",
                1,
                pages=[ExtractedPage(1, "native", tables=[extra_cell_tbl])],
            )
        },
    )
    assert res_extra_cell.cell_precision == pytest.approx(2 / 3)

    # No predicted tables
    res_none = evaluate_tables(
        gold_one,
        {
            "DOC-DE-04": DocumentExtractionResult(
                "DOC-DE-04", "docling", 1, pages=[ExtractedPage(1, "native")]
            )
        },
    )
    assert res_none.detection_recall == 0.0
    assert res_none.detection_precision == 0.0
    assert res_none.cell_f1 == 0.0


def test_runtime_end_to_end_gate_and_fail_closed_licensing_cases() -> None:
    """Gate 5 enforces startup + conversion <= 180s and Gate 8 fails closed on missing licenses."""
    from scripts.benchmarks.pdf_extraction.environment import (
        EXPECTED_DOCLING_MODEL_REPOS,
        evaluate_docling_licensing,
    )

    base_q = _make_quality_summary(reading_order=0.80, table_f1=0.70, native_accuracy=0.98)
    cand_q = _make_quality_summary(reading_order=0.86, table_f1=0.76, native_accuracy=0.98)
    good_res = {
        "min_system_avail_ram_bytes": MIN_AVAILABLE_RAM_BYTES + 1024**3,
        "total_project_plus_candidate_bytes": PROJECT_BUDGET_BYTES - 1024**3,
        "free_disk_after_bytes": 10 * 1024**3,
    }

    for rt in (
        {
            "init_seconds": 30.0,
            "gate_80p_cold_conversion_seconds": 160.0,
            "gate_80p_warm_conversion_median_seconds": 160.0,
        },
        {
            "init_seconds": 120.0,
            "gate_80p_cold_conversion_seconds": 120.0,
            "gate_80p_warm_conversion_median_seconds": 120.0,
        },
        {
            "init_seconds": 25.0,
            "gate_80p_cold_conversion_seconds": 160.0,
            "gate_80p_warm_conversion_median_seconds": 140.0,
        },
    ):
        failed_rt = evaluate_adoption_gates(
            preflight_passed=True,
            dataset_ready=True,
            baseline_quality=base_q,
            candidate_quality=cand_q,
            candidate_runtime=rt,
            candidate_resources=good_res,
            licensing_all_clear=True,
        )
        assert failed_rt.gates["gate_5_runtime_80p_le_180s"]["passed"] is False
        assert failed_rt.recommendation == "PYMUPDF_BASELINE_RETAINED"

    passed_rt = evaluate_adoption_gates(
        preflight_passed=True,
        dataset_ready=True,
        baseline_quality=base_q,
        candidate_quality=cand_q,
        candidate_runtime={
            "init_seconds": 15.0,
            "gate_80p_cold_conversion_seconds": 140.0,
            "gate_80p_warm_conversion_median_seconds": 130.0,
        },
        candidate_resources=good_res,
        licensing_all_clear=True,
    )
    assert passed_rt.gates["gate_5_runtime_80p_le_180s"]["passed"] is True
    assert passed_rt.recommendation == "DOCLING_APPROVED"

    clear_pkg_summary = {"total_packages": 2, "all_clear": True, "flagged_packages": []}
    complete_models = [
        {"repo_id": r, "revision": "rev", "license": "apache-2.0", "review_status": "PERMISSIVE"}
        for r in EXPECTED_DOCLING_MODEL_REPOS
    ]

    # Empty model inventory -> fails closed
    assert evaluate_docling_licensing(clear_pkg_summary, [])["overall_clear"] is False
    # Unknown model license -> fails closed
    assert (
        evaluate_docling_licensing(
            clear_pkg_summary,
            [
                {
                    "repo_id": EXPECTED_DOCLING_MODEL_REPOS[0],
                    "license": "UNKNOWN",
                    "review_status": "FLAG_LEGAL_REVIEW",
                },
                complete_models[1],
            ],
        )["overall_clear"]
        is False
    )
    # Package review failures (UNKNOWN, AGPL, MPL) -> all fail closed
    for status in ("FLAG_LEGAL_REVIEW", "COPYLEFT_AGPL_FLAG_LEGAL_REVIEW", "WEAK_COPYLEFT_REVIEW"):
        bad_pkg = {
            "total_packages": 2,
            "all_clear": False,
            "flagged_packages": [{"name": "dep", "review_status": status}],
        }
        assert evaluate_docling_licensing(bad_pkg, complete_models)["overall_clear"] is False

    # Complete clear inventory -> passes
    ok_lic = evaluate_docling_licensing(clear_pkg_summary, complete_models)
    assert ok_lic["overall_clear"] is True
    assert ok_lic["packages_clear"] is True
    assert ok_lic["model_weights_clear"] is True


def test_run_backend_selects_80p_gate_by_verified_actual_pages_not_manifest_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """80-page runtime gate must check actual verified PDF pages even if manifest flags 80p."""
    from scripts.benchmarks.pdf_extraction import run_backend

    pdf_path = tmp_path / "pdfs" / "short.pdf"
    pdf_path.parent.mkdir(parents=True)
    payload = b"%PDF-1.4 short"
    pdf_path.write_bytes(payload)

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "documents": [
                    {
                        "doc_id": "DOC-DE-01",
                        "category": "digital_text",
                        "language": "de",
                        "page_count": 80,
                        "file_size_bytes": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                        "local_relpath": "pdfs/short.pdf",
                        "is_runtime_gate_80p": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class _DummyAdapter:
        metadata = {"backend": "docling_cpu"}

        def initialize(self) -> float:
            return 2.5

        def convert_document(
            self, *, doc_id: str, pdf_path: Path, expected_source_page_count: int | None = None
        ) -> DocumentExtractionResult:
            return DocumentExtractionResult(
                doc_id=doc_id,
                backend="docling_cpu",
                source_page_count=expected_source_page_count or 0,
                pages=[ExtractedPage(1, "native")],
                conversion_seconds=1.0,
            )

    monkeypatch.setattr(run_backend, "_build_adapter", lambda *_a, **_kw: _DummyAdapter())
    monkeypatch.setattr(run_backend, "_inspect_source_page_count", lambda *_a, **_kw: 12)

    out_json = tmp_path / "out.json"
    rc = run_backend.main(
        [
            "--backend",
            "docling",
            "--mode",
            "benchmark",
            "--manifest",
            str(manifest_path),
            "--data-dir",
            str(tmp_path),
            "--output",
            str(out_json),
            "--repetitions",
            "1",
        ]
    )
    assert rc == 0
    out = json.loads(out_json.read_text(encoding="utf-8"))
    assert out["gate_80p_doc_ids"] == []
    assert out["gate_80p_median_seconds"] is None


def test_gpu_snapshot_serialization_and_host_environment_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """GpuSnapshot serializes GPU fields only cleanly without local paths."""
    from scripts.benchmarks.pdf_extraction import environment as env_mod
    from scripts.benchmarks.pdf_extraction.environment import (
        DiskSnapshot,
        GpuSnapshot,
        MemorySnapshot,
        TesseractInfo,
        assert_no_local_path_disclosure,
        collect_host_environment_summary,
    )

    gpu_full = GpuSnapshot(
        present=True,
        name="NVIDIA GeForce MX330",
        total_vram_mb=2048,
        used_vram_mb=128,
        tool="nvidia-smi",
    ).to_dict()
    assert gpu_full == {
        "present": True,
        "name": "NVIDIA GeForce MX330",
        "total_vram_mb": 2048,
        "used_vram_mb": 128,
        "tool": "nvidia-smi",
    }
    assert "found" not in gpu_full

    gpu_absent = GpuSnapshot(present=False).to_dict()
    assert gpu_absent == {
        "present": False,
        "name": None,
        "total_vram_mb": None,
        "used_vram_mb": None,
        "tool": "nvidia-smi",
    }

    gpu_no_vram = GpuSnapshot(
        present=True,
        name="Unknown GPU",
        total_vram_mb=None,
        used_vram_mb=None,
    ).to_dict()
    assert gpu_no_vram["present"] is True
    assert gpu_no_vram["total_vram_mb"] is None
    assert gpu_no_vram["used_vram_mb"] is None

    monkeypatch.setattr(
        env_mod,
        "inspect_disk_usage",
        lambda _p: DiskSnapshot(r"C:\Users\alice\repo", 500, 200, 300),
    )
    monkeypatch.setattr(env_mod, "inspect_memory_status", lambda: MemorySnapshot(16000, 8000))
    monkeypatch.setattr(
        env_mod,
        "inspect_gpu",
        lambda: GpuSnapshot(
            present=True, name="NVIDIA GeForce MX330", total_vram_mb=2048, used_vram_mb=0
        ),
    )
    monkeypatch.setattr(
        env_mod,
        "inspect_tesseract",
        lambda: TesseractInfo(
            found=True,
            executable=r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            tessdata_dir=r"C:\Program Files\Tesseract-OCR\tessdata",
            version="5.4.0",
            languages=["deu", "eng"],
            has_deu=True,
            has_eng=True,
        ),
    )
    monkeypatch.setattr(env_mod, "measure_directory_size", lambda _p: 123456)

    host = collect_host_environment_summary(tmp_path)
    assert host["gpu"] == gpu_full | {"used_vram_mb": 0}
    assert host["tesseract"] == {
        "found": True,
        "version": "5.4.0",
        "languages": ["deu", "eng"],
        "has_deu": True,
        "has_eng": True,
    }
    assert_no_local_path_disclosure(host)


def test_ocr_comparability_and_deu_eng_prerequisites_blocking_and_init_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """OCR prerequisite check enforces deu+eng comparability while keeping init diagnostics."""
    from scripts.benchmarks.pdf_extraction import environment as env_mod
    from scripts.benchmarks.pdf_extraction import run_benchmark
    from scripts.benchmarks.pdf_extraction.adapters.docling_adapter import DoclingBenchmarkAdapter
    from scripts.benchmarks.pdf_extraction.adapters.pymupdf_tesseract import (
        PyMuPDFTesseractBenchmarkAdapter,
    )
    from scripts.benchmarks.pdf_extraction.environment import (
        TesseractInfo,
        assert_no_local_path_disclosure,
        check_ocr_prerequisites,
    )

    # 1. Missing Tesseract binary
    miss_bin = check_ocr_prerequisites(
        TesseractInfo(found=False, executable=r"C:\secret\tess.exe", tessdata_dir=r"C:\secret\td")
    )
    assert miss_bin["ready"] is False
    assert miss_bin["status"] == "BLOCKED_OCR_LANGUAGE_PREREQUISITE"
    assert miss_bin["missing_languages"] == ["deu", "eng"]
    assert_no_local_path_disclosure(miss_bin)

    # 2. Missing deu
    miss_deu = check_ocr_prerequisites(
        TesseractInfo(found=True, languages=["eng", "osd"], has_deu=False, has_eng=True)
    )
    assert miss_deu["ready"] is False
    assert miss_deu["status"] == "BLOCKED_OCR_LANGUAGE_PREREQUISITE"
    assert miss_deu["missing_languages"] == ["deu"]

    # 3. Missing eng
    miss_eng = check_ocr_prerequisites(
        TesseractInfo(found=True, languages=["deu"], has_deu=True, has_eng=False)
    )
    assert miss_eng["ready"] is False
    assert miss_eng["missing_languages"] == ["eng"]

    # 4. Both deu + eng present
    ok_ocr = check_ocr_prerequisites(
        TesseractInfo(found=True, languages=["deu", "eng", "osd"], has_deu=True, has_eng=True)
    )
    assert ok_ocr["ready"] is True
    assert ok_ocr["status"] == "OCR_PREREQUISITE_READY"
    assert ok_ocr["missing_languages"] == []

    # 5. Matching Tesseract engine/language defaults & RapidOCR rejection
    with pytest.raises(ValueError):
        DoclingBenchmarkAdapter(ocr_engine="rapidocr")

    monkeypatch.setattr(
        "scripts.benchmarks.pdf_extraction.adapters.pymupdf_tesseract.inspect_tesseract",
        lambda: TesseractInfo(found=True, languages=["eng"], has_deu=False, has_eng=True),
    )
    monkeypatch.setattr(
        "scripts.benchmarks.pdf_extraction.adapters.docling_adapter.inspect_tesseract",
        lambda: TesseractInfo(found=True, languages=["eng"], has_deu=False, has_eng=True),
    )
    base_adapter = PyMuPDFTesseractBenchmarkAdapter()
    cand_adapter = DoclingBenchmarkAdapter()
    assert base_adapter.requested_ocr_languages == cand_adapter.requested_ocr_languages == "deu+eng"
    assert cand_adapter.requested_ocr_engine == "tesseract_cli"

    # Both adapters refuse full document conversion when deu is missing
    dummy_pdf = tmp_path / "doc.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4 x")
    base_blocked = base_adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=dummy_pdf, expected_source_page_count=3
    )
    assert base_blocked.source_page_count == 3
    assert base_blocked.error is not None
    assert "BLOCKED_OCR_LANGUAGE_PREREQUISITE" in base_blocked.error

    cand_adapter._converter = object()
    cand_blocked = cand_adapter.convert_document(
        doc_id="DOC-DE-01", pdf_path=dummy_pdf, expected_source_page_count=3
    )
    assert cand_blocked.source_page_count == 3
    assert cand_blocked.error is not None
    assert "BLOCKED_OCR_LANGUAGE_PREREQUISITE" in cand_blocked.error

    # 6. Full quality comparison blocked in run_benchmark while init-only diagnostics still work
    fake_base_py = tmp_path / "envs" / "pymupdf" / "Scripts" / "python.exe"
    fake_cand_py = tmp_path / "envs" / "docling" / "Scripts" / "python.exe"
    fake_base_py.parent.mkdir(parents=True)
    fake_cand_py.parent.mkdir(parents=True)
    fake_base_py.write_text("", encoding="utf-8")
    fake_cand_py.write_text("", encoding="utf-8")

    monkeypatch.setattr(
        run_benchmark,
        "collect_host_environment_summary",
        lambda _r: {
            "os": "Windows",
            "gpu": {
                "present": False,
                "name": None,
                "total_vram_mb": None,
                "used_vram_mb": None,
                "tool": "nvidia-smi",
            },
            "tesseract": {
                "found": True,
                "version": "5.4",
                "languages": ["eng"],
                "has_deu": False,
                "has_eng": True,
            },
            "repo_and_venv_bytes": 1000,
        },
    )
    monkeypatch.setattr(
        run_benchmark,
        "inspect_tesseract",
        lambda: TesseractInfo(found=True, languages=["eng"], has_deu=False, has_eng=True),
    )
    monkeypatch.setattr(
        run_benchmark,
        "evaluate_storage_preflight",
        lambda **_kw: env_mod.PreflightDecision(
            True, "PREFLIGHT_PASSED", "ok", 10**11, 9**11, 1000, 1000, 2000
        ),
    )
    monkeypatch.setattr(run_benchmark, "collect_installed_package_licenses", lambda _p: [])
    monkeypatch.setattr(run_benchmark, "collect_huggingface_model_licenses", lambda _p: [])

    seen_modes: list[tuple[str, str]] = []

    def _fake_subproc(*, backend: str, mode: str, **_kw: Any) -> dict[str, Any]:
        seen_modes.append((backend, mode))
        return {
            "backend": backend,
            "mode": mode,
            "init_seconds": 1.2,
            "resources": {
                "peak_rss_bytes": 60_000_000,
                "peak_rss_mb": 57.22,
                "min_system_avail_ram_bytes": 8 * 1024**3,
                "min_system_avail_ram_gb": 8.0,
                "cache_size_bytes": 0,
                "peak_scratch_bytes": 0,
                "peak_vram_used_mb": 0,
                "disk_after_free_bytes": 50 * 1024**3,
                "disk_after_free_gb": 50.0,
            },
        }

    monkeypatch.setattr(run_benchmark, "_run_subprocess_backend", _fake_subproc)
    out_report = tmp_path / "bench_out.json"
    rc = run_benchmark.main(
        [
            "--pymupdf-python",
            str(fake_base_py),
            "--docling-python",
            str(fake_cand_py),
            "--cache-dir",
            str(tmp_path / "cache"),
            "--scratch-dir",
            str(tmp_path / "scratch"),
            "--init-only-on-missing-dataset",
            "--output-json",
            str(out_report),
        ]
    )
    assert rc == 0
    report_data = json.loads(out_report.read_text(encoding="utf-8"))
    assert seen_modes == [("pymupdf", "init-only"), ("docling", "init-only")]
    assert report_data["ocr_prerequisites"]["status"] == "BLOCKED_OCR_LANGUAGE_PREREQUISITE"
    assert report_data["ocr_prerequisites"]["missing_languages"] == ["deu"]
    assert report_data["baseline_pymupdf_tesseract"]["status"] == "INIT_MEASURED_CORPUS_NOT_RUN"
    assert report_data["baseline_pymupdf_tesseract"]["runtime_and_resources"] is not None
    assert report_data["baseline_pymupdf_tesseract"]["runtime_and_resources"]["mode"] == "init-only"
    assert report_data["candidate_docling_cpu"]["status"] == "INIT_MEASURED_CORPUS_NOT_RUN"
    assert report_data["candidate_docling_cpu"]["runtime_and_resources"] is not None
    assert report_data["candidate_docling_cpu"]["runtime_and_resources"]["mode"] == "init-only"
    assert report_data["candidate_docling_cpu"]["quality_metrics"] is None
    assert report_data["gate_decision"]["recommendation"] == "INCONCLUSIVE"
    assert (
        report_data["gate_decision"]["gates"]["ocr_prerequisites"]["status"]
        == "BLOCKED_OCR_LANGUAGE_PREREQUISITE"
    )
    assert_no_local_path_disclosure(report_data)
