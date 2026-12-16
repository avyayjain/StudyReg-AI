"""Bounded resumable filesystem directory and subtree scanners without sorting."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from studyreg.storage.exceptions import StorageError, StorageIOError, StoragePathError
from studyreg.storage.paths import _reject_symlink_component, parse_canonical_uuid

SUBTREE_ENTRIES_MULTIPLIER = 4


@dataclass(slots=True)
class _SubtreeTraversalState:
    """Resumable per-candidate subtree scanner preserving iterator position across passes."""

    candidate_id: uuid.UUID
    doc_id: uuid.UUID | None
    candidate_path: Path
    latest_mtime: float
    pending_dirs: list[Path] = field(default_factory=list)
    active_dir_iter: os.ScandirIterator[str] | None = field(default=None, repr=False)
    vanished: bool = False

    @classmethod
    def start(
        cls,
        *,
        candidate_id: uuid.UUID,
        doc_id: uuid.UUID | None,
        candidate_path: Path,
        initial_mtime: float,
    ) -> _SubtreeTraversalState:
        """Initialize subtree traversal rooted at `candidate_path`."""
        return cls(
            candidate_id=candidate_id,
            doc_id=doc_id,
            candidate_path=candidate_path,
            latest_mtime=initial_mtime,
            pending_dirs=[candidate_path],
        )

    def advance(self, entry_budget: int, directory_open_budget: int) -> tuple[int, int, bool]:
        """Inspect up to `entry_budget` entries and `directory_open_budget` opens."""
        if entry_budget <= 0 or directory_open_budget <= 0:
            if self.active_dir_iter is None and not self.pending_dirs:
                return 0, 0, True
            return 0, 0, False

        entries_examined = 0
        directories_opened = 0
        try:
            while True:
                if self.active_dir_iter is None:
                    if not self.pending_dirs:
                        return entries_examined, directories_opened, True
                    if (
                        directories_opened >= directory_open_budget
                        or entries_examined >= entry_budget
                    ):
                        return entries_examined, directories_opened, False
                    next_dir = self.pending_dirs.pop()
                    directories_opened += 1
                    try:
                        if next_dir != self.candidate_path:
                            _reject_symlink_component(next_dir)
                        self.active_dir_iter = os.scandir(next_dir)
                    except FileNotFoundError:
                        if next_dir == self.candidate_path:
                            self.vanished = True
                            self.close()
                            return entries_examined, directories_opened, True
                        continue

                if entries_examined >= entry_budget:
                    return entries_examined, directories_opened, False

                try:
                    entry = next(self.active_dir_iter)
                except StopIteration:
                    self._close_active_dir()
                    continue

                entries_examined += 1
                entry_path = Path(entry.path)
                try:
                    _reject_symlink_component(entry_path)
                    stat_result = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue

                if stat_result.st_mtime > self.latest_mtime:
                    self.latest_mtime = stat_result.st_mtime
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if is_dir:
                    self.pending_dirs.append(entry_path)
        except StoragePathError:
            self.close()
            raise
        except OSError as exc:
            self.close()
            raise StorageIOError("Unable to inspect directory subtree modification time.") from exc

    def _close_active_dir(self) -> None:
        it = self.active_dir_iter
        self.active_dir_iter = None
        if it is not None:
            try:
                it.close()
            except OSError:
                pass

    def close(self) -> None:
        """Close any active subdirectory iterator and clear queued directories."""
        self._close_active_dir()
        self.pending_dirs.clear()


@dataclass(slots=True)
class ResumableDirCursor:
    """Holds incremental directory and subtree cursors across reconciliation passes."""

    _target_dir: Path | None = None
    _iterator: os.ScandirIterator[str] | None = field(default=None, repr=False)
    _active_subtree: _SubtreeTraversalState | None = field(default=None, repr=False)

    def ensure_open(self, directory: Path) -> os.ScandirIterator[str]:
        if self._iterator is None or self._target_dir != directory:
            self.close()
            self._target_dir = directory
            self._iterator = os.scandir(directory)
        return self._iterator

    def close(self) -> None:
        subtree = self._active_subtree
        self._active_subtree = None
        if subtree is not None:
            subtree.close()
        it = self._iterator
        self._iterator = None
        self._target_dir = None
        if it is not None:
            try:
                it.close()
            except OSError:
                pass


@dataclass(slots=True)
class ResumableGenerationCursor:
    """Two-level incremental cursor over `DATA_DIR/pages/{doc_id}/generations/{job_id}/`."""

    _pages_dir: Path | None = None
    _doc_iter: os.ScandirIterator[str] | None = field(default=None, repr=False)
    _gen_iter: os.ScandirIterator[str] | None = field(default=None, repr=False)
    _current_doc_id: uuid.UUID | None = None
    _current_doc_name: str | None = None
    _active_subtree: _SubtreeTraversalState | None = field(default=None, repr=False)

    def ensure_doc_iter(self, pages_dir: Path) -> os.ScandirIterator[str]:
        if self._doc_iter is None or self._pages_dir != pages_dir:
            self.close()
            self._pages_dir = pages_dir
            self._doc_iter = os.scandir(pages_dir)
        return self._doc_iter

    def open_gen_iter(self, gens_dir: Path, *, doc_id: uuid.UUID, doc_name: str) -> None:
        self.close_gen_iter()
        self._current_doc_id = doc_id
        self._current_doc_name = doc_name
        self._gen_iter = os.scandir(gens_dir)

    def close_gen_iter(self) -> None:
        it = self._gen_iter
        self._gen_iter = None
        self._current_doc_id = None
        self._current_doc_name = None
        if it is not None:
            try:
                it.close()
            except OSError:
                pass

    def close(self) -> None:
        subtree = self._active_subtree
        self._active_subtree = None
        if subtree is not None:
            subtree.close()
        self.close_gen_iter()
        it = self._doc_iter
        self._doc_iter = None
        self._pages_dir = None
        if it is not None:
            try:
                it.close()
            except OSError:
                pass


@dataclass(frozen=True, slots=True)
class BoundedScratchScanResult:
    """Bounded batch of `(job_id, latest_mtime, subtree_complete)` plus actual FS work."""

    entries: tuple[tuple[uuid.UUID, float, bool], ...]
    entries_examined: int
    reached_end: bool
    directories_opened: int = 0


@dataclass(frozen=True, slots=True)
class BoundedGenerationScanResult:
    """Bounded batch of `(doc_id, job_id, latest_mtime, subtree_complete)` plus FS work."""

    entries: tuple[tuple[uuid.UUID, uuid.UUID, float, bool], ...]
    entries_examined: int
    reached_end: bool
    directories_opened: int = 0


@dataclass(frozen=True, slots=True)
class BoundedUploadScanResult:
    """Bounded batch of `(upload_id, mtime)` plus actual FS entries examined."""

    entries: tuple[tuple[uuid.UUID, float], ...]
    entries_examined: int
    reached_end: bool


def _resolve_entry_budget(candidate_limit: int, entry_budget: int | None) -> int:
    if isinstance(candidate_limit, bool) or candidate_limit < 1:
        raise ValueError("limit must be a positive integer.")
    if entry_budget is not None:
        if isinstance(entry_budget, bool) or entry_budget < 1:
            raise ValueError("entry_budget must be a positive integer.")
        return entry_budget
    return candidate_limit * SUBTREE_ENTRIES_MULTIPLIER


def _resolve_directory_open_budget(
    directory_open_budget: int | None,
    *,
    resolved_entry_budget: int,
) -> int:
    if directory_open_budget is not None:
        if isinstance(directory_open_budget, bool) or directory_open_budget < 1:
            raise ValueError("directory_open_budget must be a positive integer.")
        return directory_open_budget
    return resolved_entry_budget


def _advance_resumable_subtree(
    subtree: _SubtreeTraversalState,
    *,
    remaining_entry_budget: int,
    remaining_directory_open_budget: int,
) -> tuple[int, int, _SubtreeTraversalState | None, bool]:
    """Advance `subtree` within entry and open budgets, closing it if finished.

    Returns `(entries_used, directories_opened, completed_state_or_none, still_pending)`.
    """
    used_entries, used_opens, completed = subtree.advance(
        remaining_entry_budget,
        remaining_directory_open_budget,
    )
    if not completed:
        return used_entries, used_opens, None, True
    vanished = subtree.vanished
    subtree.close()
    if vanished:
        return used_entries, used_opens, None, False
    return used_entries, used_opens, subtree, False


def scan_uuid_subdir_batch(
    parent_dir: Path,
    *,
    cursor: ResumableDirCursor,
    limit: int,
    entry_budget: int | None = None,
    directory_open_budget: int | None = None,
    error_context: str,
) -> BoundedScratchScanResult:
    """Incrementally examine up to `limit` scratch dirs within entry and open budgets."""
    max_entries = _resolve_entry_budget(limit, entry_budget)
    max_opens = _resolve_directory_open_budget(
        directory_open_budget,
        resolved_entry_budget=max_entries,
    )

    if not os.path.lexists(parent_dir) or parent_dir.is_symlink() or not parent_dir.is_dir():
        cursor.close()
        return BoundedScratchScanResult(
            entries=(),
            entries_examined=0,
            reached_end=True,
            directories_opened=0,
        )

    results: list[tuple[uuid.UUID, float, bool]] = []
    entries_examined = 0
    directories_opened = 0
    reached_end = False

    try:
        if cursor._active_subtree is not None:
            used_entries, used_opens, done, still_pending = _advance_resumable_subtree(
                cursor._active_subtree,
                remaining_entry_budget=max_entries - entries_examined,
                remaining_directory_open_budget=max_opens - directories_opened,
            )
            entries_examined += used_entries
            directories_opened += used_opens
            if not still_pending:
                cursor._active_subtree = None
                if done is not None:
                    results.append((done.candidate_id, done.latest_mtime, True))

        if cursor._active_subtree is None and (
            (cursor._iterator is not None and cursor._target_dir == parent_dir)
            or directories_opened < max_opens
        ):
            if cursor._iterator is None or cursor._target_dir != parent_dir:
                directories_opened += 1
            it = cursor.ensure_open(parent_dir)
            while (
                len(results) < limit
                and entries_examined < max_entries
                and directories_opened < max_opens
            ):
                try:
                    entry = next(it)
                except StopIteration:
                    cursor.close()
                    reached_end = True
                    break

                entries_examined += 1
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                parsed_id = parse_canonical_uuid(entry.name)
                if parsed_id is None:
                    continue

                entry_path = Path(entry.path)
                try:
                    initial_mtime = entry.stat(follow_symlinks=False).st_mtime
                except FileNotFoundError:
                    continue

                subtree = _SubtreeTraversalState.start(
                    candidate_id=parsed_id,
                    doc_id=None,
                    candidate_path=entry_path,
                    initial_mtime=initial_mtime,
                )
                used_entries, used_opens, done, still_pending = _advance_resumable_subtree(
                    subtree,
                    remaining_entry_budget=max_entries - entries_examined,
                    remaining_directory_open_budget=max_opens - directories_opened,
                )
                entries_examined += used_entries
                directories_opened += used_opens
                if still_pending:
                    cursor._active_subtree = subtree
                    break
                if done is not None:
                    results.append((done.candidate_id, done.latest_mtime, True))
    except StorageError:
        cursor.close()
        raise
    except FileNotFoundError:
        cursor.close()
        reached_end = True
    except OSError as exc:
        cursor.close()
        raise StorageIOError(f"Unable to scan {error_context}.") from exc

    return BoundedScratchScanResult(
        entries=tuple(results),
        entries_examined=entries_examined,
        reached_end=reached_end,
        directories_opened=directories_opened,
    )


def scan_uuid_tmp_batch(
    uploads_dir: Path,
    *,
    cursor: ResumableDirCursor,
    limit: int,
    entry_budget: int | None = None,
) -> BoundedUploadScanResult:
    """Incrementally examine up to `limit` `.tmp` candidates within `entry_budget`."""
    max_entries = _resolve_entry_budget(limit, entry_budget)

    if not os.path.lexists(uploads_dir) or uploads_dir.is_symlink() or not uploads_dir.is_dir():
        cursor.close()
        return BoundedUploadScanResult(entries=(), entries_examined=0, reached_end=True)

    results: list[tuple[uuid.UUID, float]] = []
    entries_examined = 0
    reached_end = False

    try:
        it = cursor.ensure_open(uploads_dir)
        while len(results) < limit and entries_examined < max_entries:
            try:
                entry = next(it)
            except StopIteration:
                cursor.close()
                reached_end = True
                break

            entries_examined += 1
            if not entry.name.endswith(".tmp") or entry.is_symlink():
                continue
            upload_id = parse_canonical_uuid(entry.name[:-4])
            if upload_id is None or not entry.is_file(follow_symlinks=False):
                continue
            stat_result = entry.stat(follow_symlinks=False)
            results.append((upload_id, stat_result.st_mtime))
    except StorageError:
        cursor.close()
        raise
    except FileNotFoundError:
        cursor.close()
        reached_end = True
    except OSError as exc:
        cursor.close()
        raise StorageIOError("Unable to scan staged upload directory.") from exc

    return BoundedUploadScanResult(
        entries=tuple(results),
        entries_examined=entries_examined,
        reached_end=reached_end,
    )


def scan_nested_generation_batch(
    pages_dir: Path,
    *,
    cursor: ResumableGenerationCursor,
    limit: int,
    entry_budget: int | None = None,
    directory_open_budget: int | None = None,
) -> BoundedGenerationScanResult:
    """Incrementally examine up to `limit` generations within entry and open budgets."""
    max_entries = _resolve_entry_budget(limit, entry_budget)
    max_opens = _resolve_directory_open_budget(
        directory_open_budget,
        resolved_entry_budget=max_entries,
    )

    if not os.path.lexists(pages_dir) or pages_dir.is_symlink() or not pages_dir.is_dir():
        cursor.close()
        return BoundedGenerationScanResult(
            entries=(),
            entries_examined=0,
            reached_end=True,
            directories_opened=0,
        )

    results: list[tuple[uuid.UUID, uuid.UUID, float, bool]] = []
    entries_examined = 0
    directories_opened = 0
    reached_end = False

    try:
        if cursor._active_subtree is not None:
            used_entries, used_opens, done, still_pending = _advance_resumable_subtree(
                cursor._active_subtree,
                remaining_entry_budget=max_entries - entries_examined,
                remaining_directory_open_budget=max_opens - directories_opened,
            )
            entries_examined += used_entries
            directories_opened += used_opens
            if not still_pending:
                cursor._active_subtree = None
                if done is not None:
                    assert done.doc_id is not None
                    results.append((done.doc_id, done.candidate_id, done.latest_mtime, True))

        if cursor._active_subtree is None and (
            (cursor._doc_iter is not None and cursor._pages_dir == pages_dir)
            or directories_opened < max_opens
        ):
            if cursor._doc_iter is None or cursor._pages_dir != pages_dir:
                directories_opened += 1
            doc_it = cursor.ensure_doc_iter(pages_dir)
            while (
                len(results) < limit
                and entries_examined < max_entries
                and directories_opened < max_opens
            ):
                if cursor._gen_iter is None:
                    try:
                        doc_entry = next(doc_it)
                    except StopIteration:
                        cursor.close()
                        reached_end = True
                        break

                    entries_examined += 1
                    if doc_entry.is_symlink() or not doc_entry.is_dir(follow_symlinks=False):
                        continue
                    doc_id = parse_canonical_uuid(doc_entry.name)
                    if doc_id is None:
                        continue
                    gens_dir = Path(doc_entry.path) / "generations"
                    if (
                        not os.path.lexists(gens_dir)
                        or gens_dir.is_symlink()
                        or not gens_dir.is_dir()
                    ):
                        continue
                    directories_opened += 1
                    try:
                        cursor.open_gen_iter(gens_dir, doc_id=doc_id, doc_name=doc_entry.name)
                    except FileNotFoundError:
                        continue

                assert cursor._gen_iter is not None and cursor._current_doc_id is not None
                if entries_examined >= max_entries or directories_opened >= max_opens:
                    break
                try:
                    gen_entry = next(cursor._gen_iter)
                except StopIteration:
                    cursor.close_gen_iter()
                    continue
                except FileNotFoundError:
                    cursor.close_gen_iter()
                    continue

                entries_examined += 1
                if gen_entry.is_symlink() or not gen_entry.is_dir(follow_symlinks=False):
                    continue
                job_id = parse_canonical_uuid(gen_entry.name)
                if job_id is None:
                    continue

                gen_path = Path(gen_entry.path)
                try:
                    initial_mtime = gen_entry.stat(follow_symlinks=False).st_mtime
                except FileNotFoundError:
                    continue

                subtree = _SubtreeTraversalState.start(
                    candidate_id=job_id,
                    doc_id=cursor._current_doc_id,
                    candidate_path=gen_path,
                    initial_mtime=initial_mtime,
                )
                used_entries, used_opens, done, still_pending = _advance_resumable_subtree(
                    subtree,
                    remaining_entry_budget=max_entries - entries_examined,
                    remaining_directory_open_budget=max_opens - directories_opened,
                )
                entries_examined += used_entries
                directories_opened += used_opens
                if still_pending:
                    cursor._active_subtree = subtree
                    break
                if done is not None:
                    assert done.doc_id is not None
                    results.append((done.doc_id, done.candidate_id, done.latest_mtime, True))
    except StorageError:
        cursor.close()
        raise
    except FileNotFoundError:
        cursor.close()
        reached_end = True
    except OSError as exc:
        cursor.close()
        raise StorageIOError("Unable to scan preview generation directories.") from exc

    return BoundedGenerationScanResult(
        entries=tuple(results),
        entries_examined=entries_examined,
        reached_end=reached_end,
        directories_opened=directories_opened,
    )
