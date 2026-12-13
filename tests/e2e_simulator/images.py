"""Create small, real PNG files without requiring image-processing packages."""

from __future__ import annotations

import struct
import zlib


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png_bytes(seed: int = 0) -> bytes:
    """Return a valid 32x32 RGB PNG whose pixels vary by seed."""
    width = height = 32
    red, green, blue = (seed * 37 + 60) % 256, (seed * 71 + 90) % 256, (seed * 19 + 120) % 256
    rows = b"".join(b"\x00" + bytes((red, green, blue)) * width for _ in range(height))
    header = struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b"")
