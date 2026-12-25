"""Lightweight CPU/RAM/GPU/disk resource measurement helpers (zero extra packages)."""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ResourceSnapshot:
    """Point-in-time process memory, GPU availability, and cache disk footprint."""

    rss_mb: float
    gpu_available: bool
    gpu_vram_allocated_mb: float | None
    model_cache_disk_mb: float


def measure_process_rss_mb() -> float:
    """Measure current process resident set size (RSS) in MiB using OS APIs."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_ProcessMemoryCounters),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            handle = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return round(float(counters.WorkingSetSize) / (1024.0 * 1024.0), 2)
        except Exception:  # noqa: BLE001
            return 0.0
        return 0.0

    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        return round(float(usage.ru_maxrss) / 1024.0, 2)
    except Exception:  # noqa: BLE001
        return 0.0


def inspect_gpu_vram() -> tuple[bool, float | None]:
    """Check CUDA availability without importing torch unless already installed."""
    try:
        torch_mod = importlib.import_module("torch")
        cuda = getattr(torch_mod, "cuda", None)
        if cuda is not None and cuda.is_available():
            allocated = float(cuda.memory_allocated(0)) / (1024.0 * 1024.0)
            return True, round(allocated, 2)
    except Exception:  # noqa: BLE001
        pass
    return False, None


def measure_directory_mb(directory: Path | None) -> float:
    """Measure total disk size of a directory in MiB (0.0 if missing)."""
    if directory is None or not directory.exists() or not directory.is_dir():
        return 0.0
    total_bytes = sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
    return round(float(total_bytes) / (1024.0 * 1024.0), 2)


def capture_resource_snapshot(*, model_cache_dir: Path | None = None) -> ResourceSnapshot:
    """Capture current process RAM, GPU VRAM, and optional model cache disk usage."""
    gpu_avail, vram_mb = inspect_gpu_vram()
    return ResourceSnapshot(
        rss_mb=measure_process_rss_mb(),
        gpu_available=gpu_avail,
        gpu_vram_allocated_mb=vram_mb,
        model_cache_disk_mb=measure_directory_mb(model_cache_dir),
    )
