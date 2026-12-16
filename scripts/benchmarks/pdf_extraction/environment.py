"""Runtime hardware, disk preflight, OCR discovery, and license inventory helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

PROJECT_BUDGET_BYTES = 10 * 1024**3
MIN_FREE_DISK_AFTER_BYTES = 2 * 1024**3
MIN_AVAILABLE_RAM_BYTES = 4 * 1024**3
REQUIRED_OCR_LANGUAGES: tuple[str, ...] = ("deu", "eng")
EXPECTED_DOCLING_MODEL_REPOS: tuple[str, ...] = (
    "docling-project/docling-layout-heron",
    "docling-project/docling-models",
)
_DRIVE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[/\\]")
_UNIX_USER_PATH_RE = re.compile(r"/(?:Users|home)/[^\s/\"']+")


@dataclass(frozen=True, slots=True)
class DiskSnapshot:
    """Volume disk utilization snapshot in bytes."""

    target_path: str
    total_bytes: int
    used_bytes: int
    free_bytes: int

    def to_dict(self, *, include_paths: bool = False) -> dict[str, Any]:
        """Serialize snapshot without exposing local filesystem paths by default."""
        data = {
            "total_bytes": self.total_bytes,
            "used_bytes": self.used_bytes,
            "free_bytes": self.free_bytes,
            "total_gb": round(self.total_bytes / (1024**3), 3),
            "used_gb": round(self.used_bytes / (1024**3), 3),
            "free_gb": round(self.free_bytes / (1024**3), 3),
        }
        if include_paths:
            data["target_path"] = self.target_path
        return data


@dataclass(frozen=True, slots=True)
class MemorySnapshot:
    """System physical RAM snapshot in bytes."""

    total_phys_bytes: int
    avail_phys_bytes: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot."""
        return {
            **asdict(self),
            "total_phys_gb": round(self.total_phys_bytes / (1024**3), 3),
            "avail_phys_gb": round(self.avail_phys_bytes / (1024**3), 3),
        }


@dataclass(frozen=True, slots=True)
class GpuSnapshot:
    """Observed GPU availability and VRAM capacity."""

    present: bool
    name: str | None = None
    total_vram_mb: int | None = None
    used_vram_mb: int | None = None
    tool: str = "nvidia-smi"

    def to_dict(self) -> dict[str, Any]:
        """Serialize GPU availability and VRAM capacity without local filesystem details."""
        return {
            "present": self.present,
            "name": self.name,
            "total_vram_mb": self.total_vram_mb,
            "used_vram_mb": self.used_vram_mb,
            "tool": self.tool,
        }


@dataclass(frozen=True, slots=True)
class TesseractInfo:
    """Installed Tesseract binary, languages, and tessdata path info."""

    found: bool
    executable: str | None = None
    version: str | None = None
    tessdata_dir: str | None = None
    languages: list[str] = field(default_factory=list)
    has_deu: bool = False
    has_eng: bool = False

    def to_dict(self, *, include_paths: bool = False) -> dict[str, Any]:
        """Serialize Tesseract snapshot without local executable or tessdata paths."""
        data: dict[str, Any] = {
            "found": self.found,
            "version": self.version,
            "languages": list(self.languages),
            "has_deu": self.has_deu,
            "has_eng": self.has_eng,
        }
        if include_paths:
            data["executable"] = self.executable
            data["tessdata_dir"] = self.tessdata_dir
        return data


@dataclass(frozen=True, slots=True)
class PreflightDecision:
    """Result of mandatory pre-install storage budget and headroom check."""

    passed: bool
    status: str
    reason: str
    free_disk_bytes: int
    projected_free_disk_bytes: int
    repo_and_venv_bytes: int
    estimated_benchmark_bytes: int
    projected_total_project_bytes: int
    project_budget_bytes: int = PROJECT_BUDGET_BYTES
    min_free_disk_after_bytes: int = MIN_FREE_DISK_AFTER_BYTES

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot."""
        return {
            **asdict(self),
            "free_disk_gb": round(self.free_disk_bytes / (1024**3), 3),
            "projected_free_disk_gb": round(self.projected_free_disk_bytes / (1024**3), 3),
            "repo_and_venv_gb": round(self.repo_and_venv_bytes / (1024**3), 3),
            "estimated_benchmark_gb": round(self.estimated_benchmark_bytes / (1024**3), 3),
            "projected_total_project_gb": round(self.projected_total_project_bytes / (1024**3), 3),
        }


def inspect_disk_usage(path: Path) -> DiskSnapshot:
    """Measure filesystem space for the volume containing `path`."""
    probe = path if path.exists() else path.anchor or "."
    usage = shutil.disk_usage(probe)
    return DiskSnapshot(
        target_path=str(path),
        total_bytes=usage.total,
        used_bytes=usage.used,
        free_bytes=usage.free,
    )


def inspect_memory_status() -> MemorySnapshot:
    """Measure current host total and available physical RAM without external deps."""
    if os.name == "nt":

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", wt.DWORD),
                ("dwMemoryLoad", wt.DWORD),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        mem = _MemoryStatusEx()
        mem.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            return MemorySnapshot(
                total_phys_bytes=int(mem.ullTotalPhys),
                avail_phys_bytes=int(mem.ullAvailPhys),
            )

    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        vals: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split(":", 1)
            if len(parts) == 2:
                num = parts[1].strip().split(" ", 1)[0]
                if num.isdigit():
                    vals[parts[0]] = int(num) * 1024
        if "MemTotal" in vals:
            return MemorySnapshot(
                total_phys_bytes=vals["MemTotal"],
                avail_phys_bytes=vals.get("MemAvailable", vals.get("MemFree", 0)),
            )
    return MemorySnapshot(total_phys_bytes=0, avail_phys_bytes=0)


def measure_directory_size(path: Path) -> int:
    """Recursively measure file bytes inside `path`, ignoring inaccessible transient links."""
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def inspect_gpu() -> GpuSnapshot:
    """Probe NVIDIA GPU via `nvidia-smi` if installed."""
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return GpuSnapshot(present=False)
    try:
        proc = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return GpuSnapshot(present=False)
        first = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        name = parts[0] if parts else None
        total = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        used = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
        return GpuSnapshot(present=True, name=name, total_vram_mb=total, used_vram_mb=used)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return GpuSnapshot(present=False)


def inspect_tesseract() -> TesseractInfo:
    """Inspect local Tesseract binary, version string, and installed language traineddata."""
    exe = shutil.which("tesseract")
    if exe is None:
        win_default = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        if win_default.is_file():
            exe = str(win_default)
    if exe is None:
        return TesseractInfo(found=False)

    version_str: str | None = None
    tessdata_dir: str | None = None
    langs: list[str] = []
    try:
        ver_proc = subprocess.run(
            [exe, "--version"], capture_output=True, text=True, timeout=5, check=False
        )
        if ver_proc.returncode == 0 and ver_proc.stdout.strip():
            version_str = ver_proc.stdout.strip().splitlines()[0].strip()

        lang_proc = subprocess.run(
            [exe, "--list-langs"], capture_output=True, text=True, timeout=5, check=False
        )
        combined = "\n".join(filter(None, [lang_proc.stdout, lang_proc.stderr]))
        for line in combined.splitlines():
            stripped = line.strip()
            if stripped.startswith("List of available languages"):
                if '"' in stripped:
                    tessdata_dir = stripped.split('"', 2)[1]
                continue
            if stripped:
                langs.append(stripped)
    except (OSError, subprocess.TimeoutExpired):
        return TesseractInfo(found=True, executable=exe)

    return TesseractInfo(
        found=True,
        executable=exe,
        version=version_str,
        tessdata_dir=tessdata_dir,
        languages=langs,
        has_deu="deu" in langs,
        has_eng="eng" in langs,
    )


def evaluate_storage_preflight(
    *,
    repo_root: Path,
    disk_target: Path,
    estimated_benchmark_bytes: int,
    project_budget_bytes: int = PROJECT_BUDGET_BYTES,
    min_free_disk_after_bytes: int = MIN_FREE_DISK_AFTER_BYTES,
) -> PreflightDecision:
    """Enforce mandatory 10 GB project budget and >= 2 GB free disk headroom before installs."""
    if estimated_benchmark_bytes < 0:
        raise ValueError("estimated_benchmark_bytes must be non-negative.")

    disk = inspect_disk_usage(disk_target)
    repo_and_venv_bytes = measure_directory_size(repo_root)
    projected_total = repo_and_venv_bytes + estimated_benchmark_bytes
    projected_free = disk.free_bytes - estimated_benchmark_bytes

    if projected_free < min_free_disk_after_bytes:
        return PreflightDecision(
            passed=False,
            status="BLOCKED_RESOURCE_PREFLIGHT",
            reason=(
                f"Insufficient disk headroom: free disk {projected_free / 1024**3:.2f} GB "
                f"would fall below required {min_free_disk_after_bytes / 1024**3:.2f} GB minimum."
            ),
            free_disk_bytes=disk.free_bytes,
            projected_free_disk_bytes=projected_free,
            repo_and_venv_bytes=repo_and_venv_bytes,
            estimated_benchmark_bytes=estimated_benchmark_bytes,
            projected_total_project_bytes=projected_total,
            project_budget_bytes=project_budget_bytes,
            min_free_disk_after_bytes=min_free_disk_after_bytes,
        )

    if projected_total > project_budget_bytes:
        return PreflightDecision(
            passed=False,
            status="BLOCKED_RESOURCE_PREFLIGHT",
            reason=(
                f"Project + benchmark footprint {projected_total / 1024**3:.2f} GB exceeds "
                f"the {project_budget_bytes / 1024**3:.2f} GB budget."
            ),
            free_disk_bytes=disk.free_bytes,
            projected_free_disk_bytes=projected_free,
            repo_and_venv_bytes=repo_and_venv_bytes,
            estimated_benchmark_bytes=estimated_benchmark_bytes,
            projected_total_project_bytes=projected_total,
            project_budget_bytes=project_budget_bytes,
            min_free_disk_after_bytes=min_free_disk_after_bytes,
        )

    return PreflightDecision(
        passed=True,
        status="PREFLIGHT_PASSED",
        reason="Projected footprint is within the 10 GB budget with >= 2 GB free disk headroom.",
        free_disk_bytes=disk.free_bytes,
        projected_free_disk_bytes=projected_free,
        repo_and_venv_bytes=repo_and_venv_bytes,
        estimated_benchmark_bytes=estimated_benchmark_bytes,
        projected_total_project_bytes=projected_total,
        project_budget_bytes=project_budget_bytes,
        min_free_disk_after_bytes=min_free_disk_after_bytes,
    )


def classify_license_text(raw_license: str | None, classifiers: list[str]) -> tuple[str, str]:
    """Normalize package license metadata and classify commercial/copyleft review status."""
    raw_clean = raw_license.strip() if raw_license and raw_license.strip() else ""
    if raw_clean.lower() == "unknown":
        raw_clean = ""

    cls_licenses = [
        cls.split("::")[-1].strip() for cls in classifiers if cls.startswith("License ::")
    ]

    if not raw_clean and not cls_licenses:
        return "UNKNOWN", "FLAG_LEGAL_REVIEW"

    # Legacy packages (for example SciPy) sometimes embed an entire multi-KB LICENSE.txt with
    # bundled third-party appendices referencing GPLv3 section 13 ("Affero"). Prefer explicit
    # short declarations or PyPI License classifiers when raw text is inline prose.
    if raw_clean and len(raw_clean) > 200:
        if cls_licenses:
            summary = cls_licenses[0]
            scan_texts = list(cls_licenses)
        else:
            head = raw_clean[:400].lower()
            if "apache" in head:
                summary = "Apache-2.0 (inferred from embedded text)"
            elif "bsd" in head or "redistribution and use in source and binary forms" in head:
                summary = "BSD-style (inferred from embedded text)"
            elif "mit" in head or "permission is hereby granted, free of charge" in head:
                summary = "MIT (inferred from embedded text)"
            else:
                summary = raw_clean[:117] + "..."
            scan_texts = [summary]
    else:
        scan_texts = ([raw_clean] if raw_clean else []) + cls_licenses
        summary = scan_texts[0]
        if len(summary) > 120:
            summary = summary[:117] + "..."

    lower_all = " ".join(scan_texts).lower()
    if "affero" in lower_all or "agpl" in lower_all:
        return summary, "COPYLEFT_AGPL_FLAG_LEGAL_REVIEW"
    if "gpl" in lower_all and "lgpl" not in lower_all:
        return summary, "COPYLEFT_GPL_FLAG_LEGAL_REVIEW"
    if "lgpl" in lower_all or "mpl" in lower_all:
        return summary, "WEAK_COPYLEFT_REVIEW"
    return summary, "PERMISSIVE"


def collect_huggingface_model_licenses(cache_dir: Path) -> list[dict[str, str]]:
    """Inspect cached Hugging Face model repositories for YAML frontmatter license tags."""
    hub_dir = cache_dir / "huggingface" / "hub"
    if not hub_dir.is_dir():
        return []

    rows: list[dict[str, str]] = []
    for model_dir in sorted(hub_dir.iterdir()):
        if not model_dir.is_dir() or not model_dir.name.startswith("models--"):
            continue
        repo_id = model_dir.name.removeprefix("models--").replace("--", "/")
        snapshots_dir = model_dir / "snapshots"
        revision = "unknown"
        raw_license: str | None = None
        if snapshots_dir.is_dir():
            snaps = sorted(p for p in snapshots_dir.iterdir() if p.is_dir())
            if snaps:
                revision = snaps[0].name
                readme = snaps[0] / "README.md"
                if readme.is_file():
                    text = readme.read_text(encoding="utf-8", errors="ignore")
                    if text.startswith("---"):
                        parts = text.split("---", 2)
                        if len(parts) >= 3:
                            for line in parts[1].splitlines():
                                stripped = line.strip()
                                if stripped.lower().startswith("license:"):
                                    raw_license = stripped.split(":", 1)[1].strip().strip("'\"")
                                    break
        norm_lic, status = classify_license_text(raw_license, [])
        rows.append(
            {
                "repo_id": repo_id,
                "revision": revision,
                "license": norm_lic,
                "review_status": status,
            }
        )
    return rows


def collect_installed_package_licenses(python_exe: Path) -> list[dict[str, str]]:
    """Collect installed distribution names, versions, and classified licenses from an env."""
    code = (
        "import importlib.metadata as md, json\n"
        "rows = []\n"
        "for d in md.distributions():\n"
        "    m = d.metadata\n"
        "    lic = m.get('License-Expression') or m.get('License')\n"
        "    cls = [v for v in m.get_all('Classifier', []) if v.startswith('License ::')]\n"
        "    rows.append({'name': m['Name'], 'version': d.version,\n"
        "                 'license': lic, 'classifiers': cls})\n"
        "print(json.dumps(sorted(rows, key=lambda r: r['name'].lower())))\n"
    )
    proc = subprocess.run(
        [str(python_exe), "-c", code],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    raw_rows = json.loads(proc.stdout)
    inventory: list[dict[str, str]] = []
    for row in raw_rows:
        norm_lic, status = classify_license_text(row.get("license"), row.get("classifiers", []))
        inventory.append(
            {
                "name": str(row["name"]),
                "version": str(row["version"]),
                "license": norm_lic,
                "review_status": status,
            }
        )
    return inventory


def contains_local_path_disclosure(text: str) -> bool:
    """Return True if text discloses a drive-rooted path, user profile directory, or file URI."""
    if "file://" in text.lower():
        return True
    if _DRIVE_PATH_RE.search(text):
        return True
    if _UNIX_USER_PATH_RE.search(text):
        return True
    return False


def assert_no_local_path_disclosure(payload: Any) -> None:
    """Raise ValueError if any serialized field in `payload` leaks a local path or file URI."""
    if isinstance(payload, str):
        if contains_local_path_disclosure(payload):
            raise ValueError("Tracked benchmark output must not contain local machine paths.")
        return
    if isinstance(payload, dict):
        for k, v in payload.items():
            assert_no_local_path_disclosure(str(k))
            assert_no_local_path_disclosure(v)
        return
    if isinstance(payload, (list, tuple)):
        for item in payload:
            assert_no_local_path_disclosure(item)


def evaluate_docling_licensing(
    package_summary: dict[str, Any] | None,
    model_weights: Sequence[dict[str, Any]] | None,
    *,
    expected_repos: Sequence[str] = EXPECTED_DOCLING_MODEL_REPOS,
) -> dict[str, Any]:
    """Fail closed unless both wheel packages and all expected model weights are permissive."""
    reasons: list[str] = []
    if not package_summary or int(package_summary.get("total_packages", 0)) == 0:
        packages_clear = False
        reasons.append("Docling package license inventory is missing or empty.")
    elif not bool(package_summary.get("all_clear", False)):
        packages_clear = False
        reasons.append("One or more installed Docling packages require legal review.")
    else:
        packages_clear = True

    weights_list = list(model_weights or [])
    if not weights_list:
        model_weights_clear = False
        missing_repos = list(expected_repos)
        reasons.append("Model weight license inventory is missing or empty.")
    else:
        by_repo = {str(m.get("repo_id", "")): m for m in weights_list}
        missing_repos = [repo for repo in expected_repos if repo not in by_repo]
        unresolved = [
            str(m.get("repo_id", "unknown"))
            for m in weights_list
            if m.get("review_status") != "PERMISSIVE"
        ]
        model_weights_clear = len(missing_repos) == 0 and len(unresolved) == 0
        if missing_repos:
            reasons.append(
                f"Missing expected model weight inventories: {', '.join(missing_repos)}."
            )
        if unresolved:
            reasons.append(f"Unresolved or non-permissive model licenses: {', '.join(unresolved)}.")

    return {
        "packages_clear": packages_clear,
        "model_weights_clear": model_weights_clear,
        "overall_clear": packages_clear and model_weights_clear,
        "missing_expected_models": missing_repos,
        "reasons": reasons,
    }


def check_ocr_prerequisites(
    tess_info: TesseractInfo,
    *,
    required_languages: Sequence[str] = REQUIRED_OCR_LANGUAGES,
) -> dict[str, Any]:
    """Validate identical Tesseract engine and required language availability without paths."""
    installed = set(tess_info.languages)
    missing = [lang for lang in required_languages if lang not in installed]
    ready = bool(tess_info.found and not missing)
    issues: list[str] = []
    if not tess_info.found:
        issues.append("Tesseract OCR binary was not found.")
    elif missing:
        issues.append(
            f"Missing required Tesseract traineddata for language(s): {', '.join(missing)}."
        )
    return {
        "ready": ready,
        "status": "OCR_PREREQUISITE_READY" if ready else "BLOCKED_OCR_LANGUAGE_PREREQUISITE",
        "required_engine": "tesseract_cli",
        "required_languages": list(required_languages),
        "installed_languages": list(tess_info.languages),
        "missing_languages": missing,
        "tesseract_found": tess_info.found,
        "tesseract_version": tess_info.version,
        "issues": issues,
    }


def collect_host_environment_summary(repo_root: Path) -> dict[str, Any]:
    """Capture actual host hardware, disk, RAM, GPU, Python, and Tesseract state."""
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "python_version": sys.version.split()[0],
        "python_bits": 64 if sys.maxsize > 2**32 else 32,
        "cpu_logical_cores": os.cpu_count() or 1,
        "disk": inspect_disk_usage(repo_root).to_dict(),
        "memory": inspect_memory_status().to_dict(),
        "gpu": inspect_gpu().to_dict(),
        "tesseract": inspect_tesseract().to_dict(),
        "repo_and_venv_bytes": measure_directory_size(repo_root),
    }
