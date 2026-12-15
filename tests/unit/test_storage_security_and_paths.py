"""Unit and real-symlink security tests for storage path resolution and fault handling."""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import uuid
from pathlib import Path

import pytest

from studyreg.config import Settings
from studyreg.storage import (
    ChecksumMismatchError,
    InvalidUploadError,
    LocalDocumentStorage,
    PromotionStatus,
    StorageConfigurationError,
    StorageError,
    StorageIOError,
    StoragePathError,
    create_document_storage,
)
from studyreg.storage.paths import safe_resolve_under_root, validate_relative_storage_key

pytestmark = pytest.mark.unit


def _make_storage(tmp_path: Path, *, max_upload_bytes: int = 1024 * 1024) -> LocalDocumentStorage:
    data_dir = tmp_path / "data"
    return LocalDocumentStorage(
        data_dir=data_dir,
        document_storage_dir=data_dir / "documents",
        temp_storage_dir=data_dir / "temp",
        max_upload_bytes=max_upload_bytes,
    )


@pytest.mark.parametrize(
    "unsafe_key",
    [
        "",
        "   ",
        "../outside.pdf",
        "documents/../outside.pdf",
        "./doc.pdf",
        "documents/./doc.pdf",
        "documents//doc.pdf",
        "/documents/doc.pdf",
        "C:/documents/doc.pdf",
        r"C:\documents\doc.pdf",
        r"\\server\share\doc.pdf",
        "documents/sub\\doc.pdf",
        "documents/doc.pdf/",
        "documents/doc.pdf:ads",
        "documents/bad\x00name.pdf",
    ],
)
def test_unsafe_storage_keys_rejected_across_api(tmp_path: Path, unsafe_key: str) -> None:
    """Traversal, absolute, drive, UNC, ADS, empty, and control keys are rejected."""
    with pytest.raises(StoragePathError):
        validate_relative_storage_key(unsafe_key)

    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()

    with pytest.raises(StoragePathError):
        storage.permanent_file_exists(unsafe_key)

    with pytest.raises(StoragePathError):
        storage.verify_permanent_file(unsafe_key, expected_sha256="a" * 64)

    with storage.create_staging_session() as session:
        session.write_chunk(b"%PDF-1.7\nsafe")
        session.finalize()
        with pytest.raises(StoragePathError):
            storage.promote_staged_upload(session, storage_key=unsafe_key)


def test_safe_valid_storage_keys_including_double_dots_in_filename(tmp_path: Path) -> None:
    """Valid relative keys including harmless consecutive dots in filenames resolve inside root."""
    root = tmp_path / "docs"
    resolved = safe_resolve_under_root(root, "documents/po..2026/ver_1.pdf")
    assert resolved.is_relative_to(root.resolve())


def test_real_symlink_escape_attempts_rejected(tmp_path: Path) -> None:
    """Configured symlink roots, parent subdirs, target symlinks, and dangling links fail."""
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.pdf"
    outside_secret.write_bytes(b"SECRET")

    # 1. Symlinked storage root rejected.
    symlink_root = tmp_path / "symlink_doc_root"
    os.symlink(outside_dir, symlink_root, target_is_directory=True)
    with pytest.raises(StoragePathError, match="symbolic link"):
        safe_resolve_under_root(symlink_root, "documents/doc.pdf")

    # 2. Symlinked intermediate directory inside storage root rejected.
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    docs_root = tmp_path / "data" / "documents"
    escaped_subdir = docs_root / "ver1"
    os.symlink(outside_dir, escaped_subdir, target_is_directory=True)

    with pytest.raises(StoragePathError, match="Symbolic links"):
        storage.permanent_file_exists("ver1/secret.pdf")

    with storage.create_staging_session() as session:
        session.write_chunk(b"%PDF-1.7\npayload")
        session.finalize()
        with pytest.raises(StoragePathError, match="Symbolic links"):
            storage.promote_staged_upload(session, storage_key="ver1/pwn.pdf")

    # 3. Symlinked target file and dangling symlink rejected.
    safe_dir = docs_root / "ver2"
    safe_dir.mkdir()
    file_symlink = safe_dir / "linked.pdf"
    dangling_symlink = safe_dir / "dangling.pdf"
    os.symlink(outside_secret, file_symlink)
    os.symlink(outside_dir / "missing.pdf", dangling_symlink)

    with pytest.raises(StoragePathError, match="Symbolic links"):
        storage.permanent_file_exists("ver2/linked.pdf")
    with pytest.raises(StoragePathError, match="Symbolic links"):
        storage.permanent_file_exists("ver2/dangling.pdf")

    # 4. Symlinked staging sentinel or payload rejected.
    upload_id = uuid.uuid4()
    uploads_dir = tmp_path / "data" / "temp" / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    os.symlink(outside_secret, uploads_dir / f"{upload_id}.lock")
    with pytest.raises(StoragePathError, match="Symbolic links"):
        storage.create_staging_session(upload_id=upload_id)


def test_lstat_symlink_detection_works_independently_of_os_symlink(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Explicit lstat S_ISLNK check catches symlinks even without creating OS symlinks."""
    root = tmp_path / "docs"
    root.mkdir()
    real_lstat = os.lstat

    class _FakeStat:
        st_mode = stat.S_IFLNK | 0o777

    def _fake_lstat(path: os.PathLike[str] | str) -> object:
        if Path(path).name == "sneaky.pdf":
            return _FakeStat()
        return real_lstat(path)

    monkeypatch.setattr(os, "lstat", _fake_lstat)
    with pytest.raises(StoragePathError, match="Symbolic links"):
        safe_resolve_under_root(root, "nested/sneaky.pdf")


def test_create_document_storage_and_public_error_sanitization(tmp_path: Path) -> None:
    """Factory binds Settings paths safely and StorageError scrubs host filesystem paths."""
    settings = Settings(
        DATABASE_PASS="StrongRuntimePass!99",
        MIGRATION_PASS="StrongMigratorPass!99",
        SECRET_KEY="s" * 32,
        DATA_DIR=tmp_path / "isolated_data",
        DOCUMENT_STORAGE_DIR=tmp_path / "isolated_data" / "documents",
        TEMP_STORAGE_DIR=tmp_path / "isolated_data" / "temp",
    )
    storage = create_document_storage(settings)
    storage.ensure_storage_roots()
    assert (tmp_path / "isolated_data" / "documents").is_dir()
    assert (tmp_path / "isolated_data" / "temp").is_dir()

    with pytest.raises(StorageConfigurationError):
        create_document_storage("not-settings")  # type: ignore[arg-type]

    # Public StorageError sanitizes Windows and POSIX absolute paths.
    err = StorageError("Failed opening C:\\Users\\secret\\file.pdf and /home/admin/doc.pdf")
    assert "C:\\Users\\secret" not in str(err)
    assert "/home/admin/doc.pdf" not in str(err)


def test_interrupted_promotion_and_tampered_staged_file_leave_no_partial_permanent_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Interrupted copy or post-finalization tampering aborts cleanly with no partial target."""
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()
    payload = b"%PDF-1.7\nvalid content for promotion"
    storage_key = "documents/v1/interrupted.pdf"

    # 1. Interrupted OS write leaves zero permanent or .promoting files.
    with storage.create_staging_session() as session:
        session.write_chunk(payload)
        session.finalize()

        def _boom_write(_fd: int, _data: object) -> int:
            raise OSError(errno.EIO, "Simulated disk write failure")

        monkeypatch.setattr(os, "write", _boom_write)
        with pytest.raises(StorageIOError):
            storage.promote_staged_upload(session, storage_key=storage_key)

    monkeypatch.undo()
    assert storage.permanent_file_exists(storage_key) is False
    doc_dir = tmp_path / "data" / "documents" / "documents" / "v1"
    assert list(doc_dir.iterdir()) == []

    # 2. Tampering with staged file between finalize() and promote() raises ChecksumMismatchError.
    with storage.create_staging_session() as session2:
        session2.write_chunk(payload)
        meta = session2.finalize()
        session2.payload_path.write_bytes(b"%PDF-1.7\ntampered")

        with pytest.raises(ChecksumMismatchError):
            storage.promote_staged_upload(
                session2,
                storage_key=storage_key,
                expected_sha256=meta.sha256,
            )

    assert storage.permanent_file_exists(storage_key) is False


def test_cross_volume_promotion_does_not_use_os_replace_across_roots_and_handles_race(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Promotion writes inside destination volume cleanly and handles publish races."""
    data_dir = tmp_path / "vol_a_data"
    temp_dir = tmp_path / "vol_b_temp"
    perm_dir = tmp_path / "vol_c_perm"
    storage = LocalDocumentStorage(
        data_dir=data_dir,
        document_storage_dir=perm_dir,
        temp_storage_dir=temp_dir,
    )

    payload_1 = b"%PDF-1.7\nfirst regulation bytes"
    payload_2 = b"%PDF-1.7\ndifferent racing bytes"
    sha_1 = hashlib.sha256(payload_1).hexdigest()
    storage_key = "documents/v2/cross_vol.pdf"

    # Simulate EXDEV if anything tries os.replace directly across vol_b_temp -> vol_c_perm.
    real_replace = os.replace

    def _forbid_cross_device_replace(
        src: os.PathLike[str] | str, dst: os.PathLike[str] | str
    ) -> None:
        if temp_dir.resolve() in Path(src).resolve().parents:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _forbid_cross_device_replace)

    with storage.create_staging_session() as s1:
        s1.write_chunk(payload_1)
        s1.finalize()
        res1 = storage.promote_staged_upload(s1, storage_key=storage_key, expected_sha256=sha_1)
    assert res1.status == PromotionStatus.PROMOTED
    assert res1.created is True

    # Simulate publish-time FileExistsError race when another worker published first.
    def _simulate_race_publish(
        self: object,
        promoting_path: Path,
        target_path: Path,
        storage_key_arg: str,
    ) -> None:
        raise FileExistsError("Concurrent winner published first")

    monkeypatch.setattr(
        type(storage._permanent),
        "_publish_within_destination",
        _simulate_race_publish,
    )
    with storage.create_staging_session() as s2:
        s2.write_chunk(payload_2)
        s2.finalize()
        res2 = storage.promote_staged_upload(s2, storage_key=storage_key)

    assert res2.status == PromotionStatus.CONFLICT_CHECKSUM_MISMATCH
    assert res2.created is False
    assert res2.existing_sha256 == sha_1
    assert (perm_dir / storage_key).read_bytes() == payload_1
    assert [p.name for p in (perm_dir / "documents" / "v2").iterdir()] == ["cross_vol.pdf"]


def test_finalize_requires_open_unfinalized_valid_session(tmp_path: Path) -> None:
    """Promoting unfinalized sessions or reading missing staged uploads fails explicitly."""
    storage = _make_storage(tmp_path)
    with pytest.raises(InvalidUploadError):
        storage.read_staged_metadata(uuid.uuid4())

    with storage.create_staging_session() as session:
        session.write_chunk(b"%PDF-1.7\nhello")
        with pytest.raises(InvalidUploadError, match="finalized"):
            storage.promote_staged_upload(session, storage_key="documents/v1/unfinalized.pdf")


def test_permanent_store_boundary_rejects_non_pdf_bytes_directly(tmp_path: Path) -> None:
    """PermanentDocumentStore.promote_staged_file itself rejects non-PDF bytes directly."""
    storage = _make_storage(tmp_path)
    storage.ensure_storage_roots()

    arbitrary = b"plain text pretending to be PDF"
    staged_file = tmp_path / "arbitrary.tmp"
    staged_file.write_bytes(arbitrary)
    sha = hashlib.sha256(arbitrary).hexdigest()
    target_key = "documents/direct/bad.pdf"

    with pytest.raises(InvalidUploadError, match="%PDF-") as exc_info:
        storage._permanent.promote_staged_file(
            upload_id=uuid.uuid4(),
            staged_path=staged_file,
            staged_size_bytes=len(arbitrary),
            staged_sha256=sha,
            target_storage_key=target_key,
            expected_sha256=sha,
        )
    assert exc_info.value.error_code == "INVALID_PDF_HEADER"
    assert staged_file.exists()
    assert staged_file.read_bytes() == arbitrary
    assert list((tmp_path / "data" / "documents").rglob("*")) == []
