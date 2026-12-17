"""Reproducible CLI orchestrator for StudyReg AI Phase 1E-A PDF extraction benchmark."""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from scripts.benchmarks.pdf_extraction.adapters.common import DocumentExtractionResult
from scripts.benchmarks.pdf_extraction.environment import (
    assert_no_local_path_disclosure,
    check_ocr_prerequisites,
    collect_host_environment_summary,
    collect_huggingface_model_licenses,
    collect_installed_package_licenses,
    evaluate_docling_licensing,
    evaluate_storage_preflight,
    inspect_tesseract,
    measure_directory_size,
)
from scripts.benchmarks.pdf_extraction.manifest import (
    DatasetManifest,
    GoldAnnotations,
    verify_dataset_files,
)
from scripts.benchmarks.pdf_extraction.metrics import (
    evaluate_adoption_gates,
    evaluate_backend_quality,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BENCHMARK_HOME = (
    Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "studyreg-benchmark"
)


def _run_subprocess_backend(
    *,
    python_exe: Path,
    backend: str,
    mode: str,
    output_json: Path,
    cache_dir: Path,
    scratch_dir: Path,
    manifest: Path | None = None,
    data_dir: Path | None = None,
    extractions_out: Path | None = None,
    repetitions: int = 3,
    cpu_threads: int = 4,
) -> dict[str, Any]:
    cmd = [
        str(python_exe),
        "-m",
        "scripts.benchmarks.pdf_extraction.run_backend",
        "--backend",
        backend,
        "--mode",
        mode,
        "--output",
        str(output_json),
        "--cache-dir",
        str(cache_dir),
        "--scratch-dir",
        str(scratch_dir),
        "--repetitions",
        str(repetitions),
        "--cpu-threads",
        str(cpu_threads),
    ]
    if manifest is not None and data_dir is not None:
        cmd.extend(["--manifest", str(manifest), "--data-dir", str(data_dir)])
    if extractions_out is not None:
        cmd.extend(["--extractions-out", str(extractions_out)])

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, check=True)
    return json.loads(output_json.read_text(encoding="utf-8"))


def _probe_page_counts(
    *,
    manifest_obj: DatasetManifest,
    manifest_path: Path,
    data_dir: Path,
    pymupdf_python: Path,
    docling_python: Path,
    cache_dir: Path,
    scratch_dir: Path,
) -> dict[Path, int]:
    """Independently measure source PDF page counts via isolated env before dataset approval."""
    backend: str | None = None
    python_exe: Path | None = None
    if pymupdf_python.is_file():
        backend = "pymupdf"
        python_exe = pymupdf_python
    elif docling_python.is_file():
        backend = "docling"
        python_exe = docling_python

    if backend is None or python_exe is None:
        return {}

    inspect_json = scratch_dir / "inspect_pages.json"
    res = _run_subprocess_backend(
        python_exe=python_exe,
        backend=backend,
        mode="inspect-pages",
        manifest=manifest_path,
        data_dir=data_dir,
        output_json=inspect_json,
        cache_dir=cache_dir,
        scratch_dir=scratch_dir,
    )
    raw_counts = res.get("page_counts", {})
    by_path: dict[Path, int] = {}
    root = data_dir.resolve()
    for doc in manifest_obj.documents:
        if doc.doc_id in raw_counts:
            by_path[(root / doc.local_relpath).resolve()] = int(raw_counts[doc.doc_id])
    return by_path


def _load_extractions(directory: Path) -> list[DocumentExtractionResult]:
    results: list[DocumentExtractionResult] = []
    if not directory.is_dir():
        return results
    for path in sorted(directory.glob("*.json")):
        results.append(DocumentExtractionResult.from_dict(json.loads(path.read_text("utf-8"))))
    return results


def _valid_init_measurement(payload: object, *, backend: str) -> dict[str, Any] | None:
    """Return backend-owned initialization evidence only for a valid init-only worker run."""
    if not isinstance(payload, dict):
        return None
    if payload.get("backend") != backend or payload.get("mode") != "init-only":
        return None

    def is_finite_non_negative_number(value: object) -> bool:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if value < 0:
            return False
        try:
            converted = float(value)
        except (OverflowError, ValueError):
            return False
        return math.isfinite(converted)

    def is_finite_non_negative_int(value: object) -> bool:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return False
        try:
            converted = float(value)
        except (OverflowError, ValueError):
            return False
        return math.isfinite(converted)

    init_seconds = payload.get("init_seconds")
    if not is_finite_non_negative_number(init_seconds):
        return None

    resources = payload.get("resources")
    if not isinstance(resources, dict) or not resources:
        return None

    required_fields = (
        "peak_rss_bytes",
        "peak_rss_mb",
        "min_system_avail_ram_bytes",
        "min_system_avail_ram_gb",
        "peak_scratch_bytes",
        "peak_vram_used_mb",
        "cache_size_bytes",
        "disk_after_free_bytes",
        "disk_after_free_gb",
    )
    if any(field not in resources for field in required_fields):
        return None

    integer_fields = (
        "peak_rss_bytes",
        "min_system_avail_ram_bytes",
        "peak_scratch_bytes",
        "cache_size_bytes",
        "disk_after_free_bytes",
    )
    for field in integer_fields:
        value = resources[field]
        if not is_finite_non_negative_int(value):
            return None

    finite_number_fields = (
        "peak_rss_mb",
        "min_system_avail_ram_gb",
        "disk_after_free_gb",
    )
    for field in finite_number_fields:
        value = resources[field]
        if not is_finite_non_negative_number(value):
            return None

    nullable_integer_fields = ("peak_vram_used_mb",)
    for field in nullable_integer_fields:
        value = resources[field]
        if value is not None and not is_finite_non_negative_int(value):
            return None

    return payload


def _resolve_init_measurement(
    *,
    new_payload: object,
    existing_payload: object,
    backend: str,
) -> dict[str, Any] | None:
    """Prefer a valid new init-only run, otherwise preserve valid existing evidence."""
    new_valid = _valid_init_measurement(new_payload, backend=backend)
    if new_valid is not None:
        return new_valid
    return _valid_init_measurement(existing_payload, backend=backend)


def _load_existing_init_evidence(
    output_json: Path,
    *,
    report_key: str,
    backend: str,
) -> dict[str, Any] | None:
    """Preserve prior init-only evidence when a refresh did not rerun initialization."""
    if not output_json.is_file():
        return None
    try:
        existing = json.loads(output_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(existing, dict):
        return None
    backend_report = existing.get(report_key)
    if not isinstance(backend_report, dict):
        return None
    if backend_report.get("status") != "INIT_MEASURED_CORPUS_NOT_RUN":
        return None
    runtime = backend_report.get("runtime_and_resources")
    if runtime is None:
        return None
    return _valid_init_measurement(runtime, backend=backend)


def _summarize_licenses(packages: list[dict[str, str]]) -> dict[str, Any]:
    flagged = [p for p in packages if p["review_status"] != "PERMISSIVE"]
    return {
        "total_packages": len(packages),
        "all_clear": len(flagged) == 0,
        "flagged_packages": flagged,
        "packages": packages,
    }


def main(argv: list[str] | None = None) -> int:
    """Execute preflight, isolated backend runs, quality evaluation, and sanitized report JSON."""
    parser = argparse.ArgumentParser(description="StudyReg AI Phase 1E-A PDF Benchmark")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--annotations", type=Path, default=None)
    parser.add_argument(
        "--pymupdf-python",
        type=Path,
        default=DEFAULT_BENCHMARK_HOME / "envs" / "pymupdf" / "Scripts" / "python.exe",
    )
    parser.add_argument(
        "--docling-python",
        type=Path,
        default=DEFAULT_BENCHMARK_HOME / "envs" / "docling" / "Scripts" / "python.exe",
    )
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_BENCHMARK_HOME / "cache")
    parser.add_argument("--scratch-dir", type=Path, default=DEFAULT_BENCHMARK_HOME / "scratch")
    parser.add_argument("--estimated-docling-bytes", type=int, default=3_000_000_000)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--cpu-threads", type=int, default=4)
    parser.add_argument("--init-only-on-missing-dataset", action="store_true")
    parser.add_argument(
        "--output-json",
        type=Path,
        default=REPO_ROOT / "docs" / "benchmarks" / "benchmark_results.json",
    )
    args = parser.parse_args(argv)

    env_summary = collect_host_environment_summary(REPO_ROOT)
    ocr_prereq = check_ocr_prerequisites(inspect_tesseract())
    preflight = evaluate_storage_preflight(
        repo_root=REPO_ROOT,
        disk_target=DEFAULT_BENCHMARK_HOME,
        estimated_benchmark_bytes=args.estimated_docling_bytes,
    )

    data_dir_env = os.environ.get("STUDYREG_BENCHMARK_DATA_DIR")
    resolved_data_dir = args.data_dir or (Path(data_dir_env) if data_dir_env else None)
    resolved_manifest = args.manifest or (
        resolved_data_dir / "manifest.json" if resolved_data_dir else None
    )
    resolved_annotations = args.annotations or (
        resolved_data_dir / "gold_annotations.json" if resolved_data_dir else None
    )

    dataset_report_dict: dict[str, Any] = {
        "ready": False,
        "status": "NOT_RUN",
        "issues": ["STUDYREG_BENCHMARK_DATA_DIR or --manifest not configured."],
    }
    annotations_obj: GoldAnnotations | None = None
    if (
        resolved_data_dir is not None
        and resolved_manifest is not None
        and resolved_manifest.is_file()
    ):
        manifest_obj = DatasetManifest.load(resolved_manifest)
        if resolved_annotations is not None and resolved_annotations.is_file():
            annotations_obj = GoldAnnotations.load(resolved_annotations)
        probed_counts = _probe_page_counts(
            manifest_obj=manifest_obj,
            manifest_path=resolved_manifest,
            data_dir=resolved_data_dir,
            pymupdf_python=args.pymupdf_python,
            docling_python=args.docling_python,
            cache_dir=args.cache_dir,
            scratch_dir=args.scratch_dir,
        )
        vrep = verify_dataset_files(
            manifest_obj,
            resolved_data_dir,
            annotations=annotations_obj,
            page_counter=(lambda p: probed_counts[p.resolve()]) if probed_counts else None,
            require_page_counter=True,
        )
        dataset_report_dict = vrep.to_summary_dict()

    licenses_summary: dict[str, Any] = {}
    pymupdf_env_root = args.pymupdf_python.parent.parent
    docling_env_root = args.docling_python.parent.parent
    if args.pymupdf_python.is_file():
        licenses_summary["pymupdf_env"] = _summarize_licenses(
            collect_installed_package_licenses(args.pymupdf_python)
        )
    if args.docling_python.is_file():
        licenses_summary["docling_env"] = _summarize_licenses(
            collect_installed_package_licenses(args.docling_python)
        )
    model_weights = collect_huggingface_model_licenses(args.cache_dir)
    if model_weights:
        licenses_summary["docling_model_weights"] = {
            "total_models": len(model_weights),
            "all_clear": all(m["review_status"] == "PERMISSIVE" for m in model_weights),
            "models": model_weights,
        }
    else:
        licenses_summary["docling_model_weights"] = {
            "total_models": 0,
            "all_clear": False,
            "models": [],
        }

    overall_licensing = evaluate_docling_licensing(
        licenses_summary.get("docling_env"),
        licenses_summary["docling_model_weights"]["models"],
    )
    licenses_summary["overall_evaluation"] = overall_licensing

    baseline_run: dict[str, Any] | None = None
    candidate_run: dict[str, Any] | None = None
    baseline_quality: dict[str, Any] | None = None
    candidate_quality: dict[str, Any] | None = None

    existing_baseline_run = _load_existing_init_evidence(
        args.output_json,
        report_key="baseline_pymupdf_tesseract",
        backend="pymupdf",
    )
    existing_candidate_run = _load_existing_init_evidence(
        args.output_json,
        report_key="candidate_docling_cpu",
        backend="docling",
    )

    if preflight.passed:
        if dataset_report_dict["ready"] and annotations_obj is not None and ocr_prereq["ready"]:
            local_tmp_runs = args.scratch_dir / "runs"
            if args.pymupdf_python.is_file():
                base_ext_dir = local_tmp_runs / "pymupdf_extractions"
                baseline_run = _run_subprocess_backend(
                    python_exe=args.pymupdf_python,
                    backend="pymupdf",
                    mode="benchmark",
                    manifest=resolved_manifest,
                    data_dir=resolved_data_dir,
                    extractions_out=base_ext_dir,
                    output_json=local_tmp_runs / "pymupdf_run.json",
                    cache_dir=args.cache_dir,
                    scratch_dir=args.scratch_dir / "pymupdf",
                    repetitions=args.repetitions,
                    cpu_threads=args.cpu_threads,
                )
                baseline_quality = evaluate_backend_quality(
                    annotations_obj, _load_extractions(base_ext_dir)
                )

            if args.docling_python.is_file():
                cand_ext_dir = local_tmp_runs / "docling_extractions"
                candidate_run = _run_subprocess_backend(
                    python_exe=args.docling_python,
                    backend="docling",
                    mode="benchmark",
                    manifest=resolved_manifest,
                    data_dir=resolved_data_dir,
                    extractions_out=cand_ext_dir,
                    output_json=local_tmp_runs / "docling_run.json",
                    cache_dir=args.cache_dir,
                    scratch_dir=args.scratch_dir / "docling",
                    repetitions=args.repetitions,
                    cpu_threads=args.cpu_threads,
                )
                candidate_quality = evaluate_backend_quality(
                    annotations_obj, _load_extractions(cand_ext_dir)
                )
        elif args.init_only_on_missing_dataset:
            local_tmp_runs = args.scratch_dir / "init_only"
            if args.pymupdf_python.is_file():
                new_baseline_run = _run_subprocess_backend(
                    python_exe=args.pymupdf_python,
                    backend="pymupdf",
                    mode="init-only",
                    output_json=local_tmp_runs / "pymupdf_init.json",
                    cache_dir=args.cache_dir,
                    scratch_dir=args.scratch_dir / "pymupdf",
                    cpu_threads=args.cpu_threads,
                )
                baseline_run = _resolve_init_measurement(
                    new_payload=new_baseline_run,
                    existing_payload=existing_baseline_run,
                    backend="pymupdf",
                )
            if args.docling_python.is_file():
                new_candidate_run = _run_subprocess_backend(
                    python_exe=args.docling_python,
                    backend="docling",
                    mode="init-only",
                    output_json=local_tmp_runs / "docling_init.json",
                    cache_dir=args.cache_dir,
                    scratch_dir=args.scratch_dir / "docling",
                    cpu_threads=args.cpu_threads,
                )
                candidate_run = _resolve_init_measurement(
                    new_payload=new_candidate_run,
                    existing_payload=existing_candidate_run,
                    backend="docling",
                )

    if baseline_run is None:
        baseline_run = existing_baseline_run
    if candidate_run is None:
        candidate_run = existing_candidate_run

    cand_resources_for_gate: dict[str, Any] | None = None
    if candidate_run is not None:
        res = candidate_run["resources"]
        cand_env_size = measure_directory_size(docling_env_root)
        cand_resources_for_gate = {
            "min_system_avail_ram_bytes": res.get("min_system_avail_ram_bytes"),
            "total_project_plus_candidate_bytes": (
                env_summary["repo_and_venv_bytes"]
                + cand_env_size
                + res.get("cache_size_bytes", 0)
                + res.get("peak_scratch_bytes", 0)
            ),
            "free_disk_after_bytes": res.get("disk_after_free_bytes"),
        }

    docling_lic_clear = bool(overall_licensing["overall_clear"])

    gates = evaluate_adoption_gates(
        preflight_passed=preflight.passed,
        dataset_ready=bool(dataset_report_dict["ready"]),
        baseline_quality=baseline_quality,
        candidate_quality=candidate_quality,
        candidate_runtime=candidate_run,
        candidate_resources=cand_resources_for_gate,
        licensing_all_clear=docling_lic_clear,
        ocr_prereq_ready=bool(ocr_prereq["ready"]),
        ocr_prereq_info=ocr_prereq,
    )

    report = {
        "schema_version": "1.1",
        "runtime_python": {
            "version": sys.version.split()[0],
            "bits": 64 if sys.maxsize > 2**32 else 32,
        },
        "host_environment": env_summary,
        "ocr_prerequisites": ocr_prereq,
        "storage_preflight": preflight.to_dict(),
        "isolated_env_sizes_bytes": {
            "pymupdf_env": measure_directory_size(pymupdf_env_root),
            "docling_env": measure_directory_size(docling_env_root),
            "dedicated_cache": measure_directory_size(args.cache_dir),
        },
        "dataset": dataset_report_dict,
        "baseline_pymupdf_tesseract": {
            "status": (
                "EVALUATED"
                if baseline_quality is not None
                else ("INIT_MEASURED_CORPUS_NOT_RUN" if baseline_run is not None else "NOT_RUN")
            ),
            "runtime_and_resources": baseline_run,
            "quality_metrics": baseline_quality,
        },
        "candidate_docling_cpu": {
            "status": (
                "BLOCKED_RESOURCE_PREFLIGHT"
                if not preflight.passed
                else (
                    "EVALUATED"
                    if candidate_quality is not None
                    else (
                        "INIT_MEASURED_CORPUS_NOT_RUN" if candidate_run is not None else "NOT_RUN"
                    )
                )
            ),
            "runtime_and_resources": candidate_run,
            "quality_metrics": candidate_quality,
        },
        "licensing": licenses_summary,
        "gate_decision": gates.to_dict(),
    }

    assert_no_local_path_disclosure(report)
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
