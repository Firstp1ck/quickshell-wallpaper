"""Image dimensions from file headers alone, without any image decoder.

Pillow's WebP plugin allocates the whole canvas inside ``Image.open()``, and its
own guard only refuses images above twice the configured limit. Reading the
header first keeps every oversized file away from it.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from fractions import Fraction
from typing import BinaryIO

MAX_EXIF_BYTES = 1024 * 1024

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# SOF0 to SOF15 without DHT (C4), JPG (C8) and DAC (CC), which share the range.
JPEG_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
JPEG_START_OF_SCAN = 0xDA
JPEG_APP1 = 0xE1
BMP_LONG_HEADERS = (40, 52, 56, 64, 108, 124)


class ImageHeaderError(ValueError):
    """The format was recognized, but its header is unusable."""


@dataclass(frozen=True)
class ImageHeader:
    """Stored size and raw EXIF data, if any."""

    width: int
    height: int
    exif: bytes = b""


def read_image_header(stream: BinaryIO) -> ImageHeader | None:
    """Parse a PNG, JPEG, WebP or BMP header and rewind the stream.

    Returns None if the format is unknown or its header is unusual, in which
    case Pillow may judge the file. A malformed WebP raises ImageHeaderError
    instead, because Pillow must not open a WebP of unknown size.
    """
    stream.seek(0)
    start = stream.read(12)
    try:
        if start.startswith(PNG_SIGNATURE):
            return _read_png(stream)
        if start.startswith(b"\xff\xd8\xff"):
            return _read_jpeg(stream)
        if start.startswith(b"BM"):
            return _read_bmp(stream)
        if start[:4] == b"RIFF" and start[8:] == b"WEBP":
            return _read_webp(stream)
        return None
    finally:
        stream.seek(0)


def read_gif_header(stream: BinaryIO) -> tuple[int, int, str]:
    """Return a GIF's stored width, height and pixel aspect such as ``"1:1"``.

    Separate from read_image_header() because hyprpaper cannot show a GIF, so a
    GIF with a still image's name must not pass as one.
    """
    start = stream.read(13)
    if len(start) != 13 or start[:6] not in (b"GIF87a", b"GIF89a"):
        raise ImageHeaderError("GIF header is damaged")
    width, height = struct.unpack("<HH", start[6:10])
    if not width or not height:
        raise ImageHeaderError("GIF has no size")
    if not start[12]:
        return width, height, "1:1"
    ratio = Fraction(start[12] + 15, 64)
    return width, height, f"{ratio.numerator}:{ratio.denominator}"


def _read_png(stream: BinaryIO) -> ImageHeader | None:
    stream.seek(8)
    ihdr = stream.read(25)
    if len(ihdr) != 25 or ihdr[:8] != b"\x00\x00\x00\rIHDR":
        return None
    if zlib.crc32(ihdr[4:21]) != int.from_bytes(ihdr[21:], "big"):
        return None
    width, height = struct.unpack(">II", ihdr[8:16])
    exif = b""
    while len(chunk := stream.read(8)) == 8:
        length, kind = int.from_bytes(chunk[:4], "big"), chunk[4:]
        if kind == b"IDAT":
            return ImageHeader(width, height, exif)
        if kind == b"eXIf" and length <= MAX_EXIF_BYTES:
            exif = stream.read(length)
            stream.seek(4, 1)
        else:
            stream.seek(length + 4, 1)
    return None


def _read_jpeg(stream: BinaryIO) -> ImageHeader | None:
    stream.seek(2)
    size, exif = None, b""
    while stream.read(1) == b"\xff":
        marker = stream.read(1)
        while marker == b"\xff":
            marker = stream.read(1)
        length = int.from_bytes(stream.read(2), "big")
        if not marker or length < 2:
            return None
        if marker[0] == JPEG_START_OF_SCAN:
            return ImageHeader(*size, exif) if size else None
        if marker[0] in JPEG_SOF:
            frame = stream.read(length - 2)
            if len(frame) < 5:
                return None
            height, width = struct.unpack(">HH", frame[1:5])
            size = width, height
        elif marker[0] == JPEG_APP1:
            segment = stream.read(length - 2)
            if segment.startswith(b"Exif\0\0") and len(exif) <= MAX_EXIF_BYTES:
                # Long EXIF data continues in further segments, each with its own prefix.
                exif += segment[6:] if exif else segment
        else:
            stream.seek(length - 2, 1)
    return None


def _read_bmp(stream: BinaryIO) -> ImageHeader | None:
    stream.seek(14)
    dib = stream.read(12)
    if len(dib) != 12:
        return None
    header_size = int.from_bytes(dib[:4], "little")
    if header_size == 12:
        return ImageHeader(*struct.unpack("<HH", dib[4:8]))
    if header_size not in BMP_LONG_HEADERS:
        return None
    # A negative height marks rows stored from top to bottom.
    width, height = struct.unpack("<Ii", dib[4:])
    return ImageHeader(width, abs(height))


def _read_webp(stream: BinaryIO) -> ImageHeader:
    stream.seek(12)
    chunk = stream.read(8)
    body = stream.read(10)
    kind, length = chunk[:4], int.from_bytes(chunk[4:], "little")
    if kind == b"VP8 " and length >= 10 and len(body) == 10 and body[3:6] == b"\x9d\x01\x2a":
        width, height = struct.unpack("<HH", body[6:])
        # The upper two bits only hold a display scale.
        return ImageHeader(width & 0x3FFF, height & 0x3FFF)
    if kind == b"VP8L" and length >= 5 and len(body) >= 5 and body[0] == 0x2F:
        bits = int.from_bytes(body[1:5], "little")
        return ImageHeader((bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1)
    if kind == b"VP8X" and length >= 10 and len(body) == 10:
        width = int.from_bytes(body[4:7], "little") + 1
        height = int.from_bytes(body[7:10], "little") + 1
        has_exif = body[0] & 0x08
        exif = _find_webp_exif(stream, 20 + length + length % 2) if has_exif else b""
        return ImageHeader(width, height, exif)
    raise ImageHeaderError("WebP header is damaged")


def parse_exif_orientation(data: bytes) -> int:
    """Return EXIF orientation (1..8) from raw TIFF/EXIF bytes without Pillow."""
    if not data:
        return 1
    if data.startswith(b"Exif\x00\x00"):
        data = data[6:]
    if len(data) < 8:
        return 1
    order = "<" if data[:2] == b"II" else ">" if data[:2] == b"MM" else ""
    if not order:
        return 1
    try:
        magic, ifd_offset = struct.unpack(order + "HI", data[2:8])
        if magic != 42 or ifd_offset + 2 > len(data):
            return 1
        (count,) = struct.unpack(order + "H", data[ifd_offset : ifd_offset + 2])
        pos = ifd_offset + 2
        for _ in range(min(count, 256)):
            if pos + 12 > len(data):
                break
            tag, field_type, num = struct.unpack(order + "HHI", data[pos : pos + 8])
            if tag == 0x0112 and field_type == 3 and num >= 1:
                (value,) = struct.unpack(order + "H", data[pos + 8 : pos + 10])
                return value if 1 <= value <= 8 else 1
            pos += 12
    except struct.error:
        return 1
    return 1


def _find_webp_exif(stream: BinaryIO, position: int) -> bytes:
    stream.seek(position)
    while len(chunk := stream.read(8)) == 8:
        length = int.from_bytes(chunk[4:], "little")
        if chunk[:4] == b"EXIF":
            return stream.read(length) if length <= MAX_EXIF_BYTES else b""
        stream.seek(length + length % 2, 1)
    return b""
