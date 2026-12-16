"""Isolated subprocess worker executing one parser backend with RAM/VRAM profiling."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import threading
import time
from pathlib import Path
from typing import Any

from scripts.benchmarks.pdf_extraction.environment import (
    inspect_disk_usage,
    inspect_gpu,
    inspect_memory_status,
    measure_directory_size,
)
from scripts.benchmarks.pdf_extraction.manifest import DatasetManifest


class _ResourceMonitor:
    """Poll process-tree RSS, system available RAM, and scratch disk usage at 50 ms cadence."""

    def __init__(self, *, scratch_dir: Path | None = None, interval_s: float = 0.05) -> None:
        self._scratch_dir = scratch_dir
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.peak_rss_bytes = 0
        self.min_avail_ram_bytes: int | None = None
        self.peak_scratch_bytes = 0
        self.peak_vram_used_mb: int | None = None

    def _sample(self) -> None:
        try:
            import psutil

            proc = psutil.Process(os.getpid())
            rss = proc.memory_info().rss
            for child in proc.children(recursive=True):
                try:
                    rss += child.memory_info().rss
                except psutil.Error:
                    pass
        except Exception:
            rss = 0

        if rss > self.peak_rss_bytes:
            self.peak_rss_bytes = rss

        mem = inspect_memory_status()
        if mem.avail_phys_bytes > 0 and (
            self.min_avail_ram_bytes is None or mem.avail_phys_bytes < self.min_avail_ram_bytes
        ):
            self.min_avail_ram_bytes = mem.avail_phys_bytes

        if self._scratch_dir is not None and self._scratch_dir.exists():
            sc_bytes = measure_directory_size(self._scratch_dir)
            if sc_bytes > self.peak_scratch_bytes:
                self.peak_scratch_bytes = sc_bytes

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self._interval_s)

    def __enter__(self) -> _ResourceMonitor:
        self._sample()
        gpu = inspect_gpu()
        self.peak_vram_used_mb = gpu.used_vram_mb
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._sample()
        gpu_end = inspect_gpu()
        if gpu_end.used_vram_mb is not None and (
            self.peak_vram_used_mb is None or gpu_end.used_vram_mb > self.peak_vram_used_mb
        ):
            self.peak_vram_used_mb = gpu_end.used_vram_mb


def _inspect_source_page_count(backend: str, pdf_path: Path) -> int:
    """Independently measure source PDF page count outside parser output objects."""
    if backend == "pymupdf":
        import pymupdf as fitz

        with fitz.open(pdf_path) as doc:
            return int(doc.page_count)
    import pypdfium2

    pdf = pypdfium2.PdfDocument(str(pdf_path))
    try:
        return int(len(pdf))
    finally:
        pdf.close()


def _build_adapter(backend: str, *, cpu_threads: int, artifacts_path: Path | None) -> Any:
    if backend == "pymupdf":
        from scripts.benchmarks.pdf_extraction.adapters.pymupdf_tesseract import (
            PyMuPDFTesseractBenchmarkAdapter,
        )

        return PyMuPDFTesseractBenchmarkAdapter(ocr_languages="deu+eng")
    if backend == "docling":
        from scripts.benchmarks.pdf_extraction.adapters.docling_adapter import (
            DoclingBenchmarkAdapter,
        )

        return DoclingBenchmarkAdapter(
            cpu_threads=cpu_threads,
            ocr_engine="tesseract_cli",
            ocr_languages="deu+eng",
            artifacts_path=artifacts_path,
        )
    raise ValueError(f"Unsupported backend: {backend}")


def main(argv: list[str] | None = None) -> int:
    """Run init-only or full benchmark for a single isolated backend."""
    parser = argparse.ArgumentParser(
        description="Execute isolated PDF extraction benchmark worker."
    )
    parser.add_argument("--backend", choices=["pymupdf", "docling"], required=True)
    parser.add_argument(
        "--mode",
        choices=["init-only", "benchmark", "inspect-pages"],
        required=True,
    )
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--extractions-out", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--scratch-dir", type=Path)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--cpu-threads", type=int, default=4)
    args = parser.parse_args(argv)

    if args.cache_dir is not None:
        args.cache_dir.mkdir(parents=True, exist_ok=True)
        os.environ["HF_HOME"] = str(args.cache_dir / "huggingface")
        os.environ["TORCH_HOME"] = str(args.cache_dir / "torch")
        os.environ["RAPIDOCR_HOME"] = str(args.cache_dir / "rapidocr")

    if args.scratch_dir is not None:
        args.scratch_dir.mkdir(parents=True, exist_ok=True)
        os.environ["TMP"] = str(args.scratch_dir)
        os.environ["TEMP"] = str(args.scratch_dir)

    if args.mode == "inspect-pages":
        if args.manifest is None or args.data_dir is None:
            raise ValueError("--manifest and --data-dir are required for --mode inspect-pages.")
        manifest = DatasetManifest.load(args.manifest)
        counts: dict[str, int] = {}
        for doc in manifest.documents:
            pdf_path = (args.data_dir / doc.local_relpath).resolve()
            counts[doc.doc_id] = _inspect_source_page_count(args.backend, pdf_path)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps({"page_counts": counts}, indent=2), encoding="utf-8")
        return 0

    disk_before = inspect_disk_usage(args.output.parent)
    adapter = _build_adapter(
        args.backend,
        cpu_threads=args.cpu_threads,
        artifacts_path=None,
    )

    payload: dict[str, Any] = {
        "backend": args.backend,
        "mode": args.mode,
        "disk_before": disk_before.to_dict(),
    }

    with _ResourceMonitor(scratch_dir=args.scratch_dir) as monitor:
        init_seconds = adapter.initialize()
        payload["init_seconds"] = round(init_seconds, 4)
        payload["adapter_metadata"] = adapter.metadata

        if args.mode == "benchmark":
            if args.manifest is None or args.data_dir is None:
                raise ValueError("--manifest and --data-dir are required for --mode benchmark.")
            manifest = DatasetManifest.load(args.manifest)
            runs_summary: list[dict[str, Any]] = []
            gate_80p_doc_ids: list[str] = []
            gate_80p_rep_totals: list[float] = []
            last_extractions: dict[str, dict[str, Any]] = {}

            actual_counts: dict[str, int] = {}
            for doc in manifest.documents:
                pdf_path = (args.data_dir / doc.local_relpath).resolve()
                cnt = _inspect_source_page_count(args.backend, pdf_path)
                actual_counts[doc.doc_id] = cnt
                if cnt >= 80:
                    gate_80p_doc_ids.append(doc.doc_id)

            for rep in range(1, max(1, args.repetitions) + 1):
                rep_doc_times: dict[str, float] = {}
                rep_80p_total = 0.0
                rep_start = time.perf_counter()
                for doc in manifest.documents:
                    pdf_path = (args.data_dir / doc.local_relpath).resolve()
                    res = adapter.convert_document(
                        doc_id=doc.doc_id,
                        pdf_path=pdf_path,
                        expected_source_page_count=actual_counts[doc.doc_id],
                    )
                    rep_doc_times[doc.doc_id] = round(res.conversion_seconds, 4)
                    if doc.doc_id in gate_80p_doc_ids:
                        rep_80p_total += res.conversion_seconds
                    if rep == 1:
                        last_extractions[doc.doc_id] = res.to_dict()
                rep_total = time.perf_counter() - rep_start
                if gate_80p_doc_ids:
                    gate_80p_rep_totals.append(rep_80p_total)
                runs_summary.append(
                    {
                        "repetition": rep,
                        "cold_run": rep == 1,
                        "conversion_only_seconds": round(rep_total, 4),
                        "end_to_end_with_init_seconds": round(init_seconds + rep_total, 4),
                        "doc_seconds": rep_doc_times,
                    }
                )

            if args.extractions_out is not None:
                args.extractions_out.mkdir(parents=True, exist_ok=True)
                for doc_id, data in last_extractions.items():
                    (args.extractions_out / f"{doc_id}.json").write_text(
                        json.dumps(data, indent=2),
                        encoding="utf-8",
                    )

            conv_totals = [r["conversion_only_seconds"] for r in runs_summary]
            payload["runs"] = runs_summary
            payload["model_download_seconds"] = None
            payload["warm_init_seconds"] = round(init_seconds, 4)
            payload["warm_median_seconds"] = round(statistics.median(conv_totals), 4)
            payload["gate_80p_doc_ids"] = gate_80p_doc_ids
            payload["gate_80p_conversion_runs_seconds"] = [round(x, 4) for x in gate_80p_rep_totals]
            if gate_80p_rep_totals:
                cold_conv = gate_80p_rep_totals[0]
                warm_conv_pool = (
                    gate_80p_rep_totals[1:] if len(gate_80p_rep_totals) > 1 else gate_80p_rep_totals
                )
                warm_conv_med = statistics.median(warm_conv_pool)
                cold_e2e = init_seconds + cold_conv
                warm_e2e = init_seconds + warm_conv_med
                payload["gate_80p_conversion_median_seconds"] = round(
                    statistics.median(gate_80p_rep_totals), 4
                )
                payload["gate_80p_cold_conversion_seconds"] = round(cold_conv, 4)
                payload["gate_80p_warm_conversion_median_seconds"] = round(warm_conv_med, 4)
                payload["gate_80p_cold_end_to_end_seconds"] = round(cold_e2e, 4)
                payload["gate_80p_warm_end_to_end_seconds"] = round(warm_e2e, 4)
                payload["gate_80p_median_seconds"] = round(max(cold_e2e, warm_e2e), 4)
            else:
                payload["gate_80p_conversion_median_seconds"] = None
                payload["gate_80p_cold_conversion_seconds"] = None
                payload["gate_80p_warm_conversion_median_seconds"] = None
                payload["gate_80p_cold_end_to_end_seconds"] = None
                payload["gate_80p_warm_end_to_end_seconds"] = None
                payload["gate_80p_median_seconds"] = None

    disk_after = inspect_disk_usage(args.output.parent)
    payload["resources"] = {
        "peak_rss_bytes": monitor.peak_rss_bytes,
        "peak_rss_mb": round(monitor.peak_rss_bytes / (1024**2), 2),
        "min_system_avail_ram_bytes": monitor.min_avail_ram_bytes,
        "min_system_avail_ram_gb": (
            round(monitor.min_avail_ram_bytes / (1024**3), 3)
            if monitor.min_avail_ram_bytes is not None
            else None
        ),
        "peak_scratch_bytes": monitor.peak_scratch_bytes,
        "peak_vram_used_mb": monitor.peak_vram_used_mb,
        "cache_size_bytes": measure_directory_size(args.cache_dir) if args.cache_dir else 0,
        "disk_after_free_bytes": disk_after.free_bytes,
        "disk_after_free_gb": round(disk_after.free_bytes / (1024**3), 3),
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
