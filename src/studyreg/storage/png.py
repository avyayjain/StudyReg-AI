"""Minimal dependency-free PNG generation and structural verification helpers."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from studyreg.storage.schemas import PNG_MAGIC_HEADER

_MAX_PNG_CHUNK_BYTES = 64 * 1024 * 1024
_CRC_STREAM_CHUNK_BYTES = 64 * 1024


def _pack_png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    length_bytes = struct.pack(">I", len(payload))
    crc_value = zlib.crc32(chunk_type)
    crc_value = zlib.crc32(payload, crc_value) & 0xFFFFFFFF
    return length_bytes + chunk_type + payload + struct.pack(">I", crc_value)


def build_minimal_valid_png_bytes() -> bytes:
    """Build a valid RFC 2083 1x1 grayscale PNG byte payload without external dependencies."""
    ihdr_payload = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    idat_payload = zlib.compress(b"\x00\xff")
    return (
        PNG_MAGIC_HEADER
        + _pack_png_chunk(b"IHDR", ihdr_payload)
        + _pack_png_chunk(b"IDAT", idat_payload)
        + _pack_png_chunk(b"IEND", b"")
    )


def _is_ascii_chunk_type(chunk_type: bytes) -> bool:
    return len(chunk_type) == 4 and all((65 <= b <= 90) or (97 <= b <= 122) for b in chunk_type)


def validate_png_file(path: Path) -> bool:
    """Verify a regular file contains a valid PNG signature, CRCs, IHDR, IDAT, and IEND."""
    try:
        with path.open("rb") as handle:
            signature = handle.read(len(PNG_MAGIC_HEADER))
            if signature != PNG_MAGIC_HEADER:
                return False

            chunk_index = 0
            saw_idat = False
            while True:
                header = handle.read(8)
                if len(header) != 8:
                    return False

                length, chunk_type = struct.unpack(">I4s", header)
                if length > _MAX_PNG_CHUNK_BYTES or not _is_ascii_chunk_type(chunk_type):
                    return False
                if chunk_index == 0 and (chunk_type != b"IHDR" or length != 13):
                    return False

                crc = zlib.crc32(chunk_type)
                remaining = length
                ihdr_buf = bytearray()
                while remaining > 0:
                    piece = handle.read(min(_CRC_STREAM_CHUNK_BYTES, remaining))
                    if not piece:
                        return False
                    crc = zlib.crc32(piece, crc)
                    if chunk_index == 0:
                        ihdr_buf.extend(piece)
                    remaining -= len(piece)

                crc_bytes = handle.read(4)
                if len(crc_bytes) != 4:
                    return False
                (expected_crc,) = struct.unpack(">I", crc_bytes)
                if (crc & 0xFFFFFFFF) != expected_crc:
                    return False

                if chunk_index == 0:
                    width, height = struct.unpack(">II", bytes(ihdr_buf[:8]))
                    if width == 0 or height == 0:
                        return False

                if chunk_type == b"IDAT" and length > 0:
                    saw_idat = True
                elif chunk_type == b"IEND":
                    if length != 0 or not saw_idat:
                        return False
                    # Reject trailing bytes after the IEND terminator.
                    return handle.read(1) == b""

                chunk_index += 1
    except OSError:
        return False
