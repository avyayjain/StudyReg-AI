"""Reproducible CLI orchestrator for StudyReg AI Phase 1E-A PDF extraction benchmark."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from scripts.benchmarks.pdf_extraction.adapters.common import DocumentExtractionResult
from scripts.benchmarks.pdf_extraction.environment import (
    collect_host_environment_summary,
    collect_huggingface_model_licenses,
    collect_installed_package_licenses,
    evaluate_storage_preflight,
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


def _load_extractions(directory: Path) -> list[DocumentExtractionResult]:
    results: list[DocumentExtractionResult] = []
    if not directory.is_dir():
        return results
    for path in sorted(directory.glob("*.json")):
        results.append(DocumentExtractionResult.from_dict(json.loads(path.read_text("utf-8"))))
    return results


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
        vrep = verify_dataset_files(manifest_obj, resolved_data_dir, annotations=annotations_obj)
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

    baseline_run: dict[str, Any] | None = None
    candidate_run: dict[str, Any] | None = None
    baseline_quality: dict[str, Any] | None = None
    candidate_quality: dict[str, Any] | None = None

    if preflight.passed:
        if dataset_report_dict["ready"] and annotations_obj is not None:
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
                baseline_run = _run_subprocess_backend(
                    python_exe=args.pymupdf_python,
                    backend="pymupdf",
                    mode="init-only",
                    output_json=local_tmp_runs / "pymupdf_init.json",
                    cache_dir=args.cache_dir,
                    scratch_dir=args.scratch_dir / "pymupdf",
                    cpu_threads=args.cpu_threads,
                )
            if args.docling_python.is_file():
                candidate_run = _run_subprocess_backend(
                    python_exe=args.docling_python,
                    backend="docling",
                    mode="init-only",
                    output_json=local_tmp_runs / "docling_init.json",
                    cache_dir=args.cache_dir,
                    scratch_dir=args.scratch_dir / "docling",
                    cpu_threads=args.cpu_threads,
                )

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

    docling_lic_clear = (
        licenses_summary["docling_env"]["all_clear"] if "docling_env" in licenses_summary else None
    )
    if docling_lic_clear is True and "docling_model_weights" in licenses_summary:
        docling_lic_clear = bool(licenses_summary["docling_model_weights"]["all_clear"])

    gates = evaluate_adoption_gates(
        preflight_passed=preflight.passed,
        dataset_ready=bool(dataset_report_dict["ready"]),
        baseline_quality=baseline_quality,
        candidate_quality=candidate_quality,
        candidate_runtime=candidate_run,
        candidate_resources=cand_resources_for_gate,
        licensing_all_clear=docling_lic_clear,
    )

    report = {
        "schema_version": "1.0",
        "python_executable": sys.executable,
        "host_environment": env_summary,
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

    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
