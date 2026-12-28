"""On-disk thumbnail cache and short-lived thumbnail worker process.

Running ``python3 -B -u -m backend.thumbs --worker <cache_dir>`` serves
newline-delimited JSON requests ``{"path", "mtime_ns", "size_bytes", "kind", "source_key"}`` and
answers ``{"thumb", "error"}`` until stdin closes, letting the parent helper
keep Pillow's decode heap outside its long-lived process.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable
from typing import BinaryIO

from backend.media import GIF, STILL, FileKey, check_unchanged

THUMB_VERSION = 1
POSTER_VERSION = 2
THUMB_SIZE = (480, 270)
JPEG_QUALITY = 82
BACKGROUND = (17, 17, 27)
MAX_CACHE_BYTES = 256 * 1024 * 1024
TEMP_SUFFIX = ".tmp"
STALE_TEMP_SECONDS = 3600
TOUCH_INTERVAL_SECONDS = 3600
REDUCING_GAP = 3.0


def default_cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "quickshell-wallpaper", "thumbs")


class ThumbnailCache:
    """Creates thumbnails and keeps the cache below ``max_bytes``."""

    def __init__(self, directory: str | None = None, max_bytes: int = MAX_CACHE_BYTES):
        self.directory = directory or default_cache_dir()
        self.max_bytes = max_bytes

    def filename_for(self, canonical_path: str, mtime_ns: int, size: int) -> str:
        """Return the name of a still's thumbnail."""
        width, height = THUMB_SIZE
        return _hashed(f"v{THUMB_VERSION}|{canonical_path}|{mtime_ns}|{size}|{width}x{height}")

    def poster_filename_for(self, source: FileKey, kind: str) -> str:
        """Return the name of a GIF's or video's poster.

        Unlike a still's name it changes when another file of the same size and
        modification time takes the path.
        """
        # The device number is left out because it may differ after a reboot.
        path, _device, inode, mtime_ns, ctime_ns, size = source
        width, height = THUMB_SIZE
        return _hashed(
            f"{kind}-v{POSTER_VERSION}|{path}|{inode}|{mtime_ns}|{ctime_ns}|{size}|{width}x{height}"
        )

    def path_for(self, canonical_path: str, mtime_ns: int, size: int) -> str:
        return os.path.join(self.directory, self.filename_for(canonical_path, mtime_ns, size))

    def poster_path_for(self, source: FileKey, kind: str) -> str:
        return os.path.join(self.directory, self.poster_filename_for(source, kind))

    def lookup_existing(self) -> dict[str, float]:
        """Snapshot existing thumbnail filenames -> mtime in one directory scan."""
        existing: dict[str, float] = {}
        try:
            with os.scandir(self.directory) as entries:
                for entry in entries:
                    if not entry.name.endswith(".jpg"):
                        continue
                    with contextlib.suppress(OSError):
                        existing[entry.name] = entry.stat(follow_symlinks=False).st_mtime
        except OSError:
            pass
        return existing

    def touch_if_stale(self, target: str, known_mtime: float | None = None) -> None:
        """Update mtime for LRU pruning only when older than TOUCH_INTERVAL_SECONDS."""
        now = time.time()
        if known_mtime is None:
            try:
                known_mtime = os.stat(target).st_mtime
            except OSError:
                return
        if now - known_mtime >= TOUCH_INTERVAL_SECONDS:
            with contextlib.suppress(OSError):
                os.utime(target)

    def get_or_create(self, canonical_path: str, mtime_ns: int, size: int) -> str:
        """Return the thumbnail path of a still. Raises if it cannot be decoded."""
        target = self.path_for(canonical_path, mtime_ns, size)
        if not self._reuse(target):
            self._save_image(target, render_thumbnail(canonical_path))
        return target

    def get_or_create_gif_poster(self, source: FileKey) -> str:
        """Return the poster path of a listed GIF.

        Raises FileChangedError if the path holds another file by now, or
        whatever the decoder raises.
        """
        target = self.poster_path_for(source, GIF)
        check_unchanged(source)
        if not self._reuse(target):
            poster = render_gif_poster(source[0])
            check_unchanged(source)
            self._save_image(target, poster)
        return target

    def _reuse(self, target: str) -> bool:
        """Whether the file exists; if so, it counts as recently used."""
        try:
            info = os.stat(target)
            # prune() evicts by mtime; throttle touches to avoid write churn on every open.
            if time.time() - info.st_mtime >= TOUCH_INTERVAL_SECONDS:
                with contextlib.suppress(OSError):
                    os.utime(target)
            return True
        except FileNotFoundError:
            return False

    def _save_image(self, target: str, image) -> None:
        self._write(target, lambda stream: image.save(stream, format="JPEG", quality=JPEG_QUALITY))

    def store(self, target: str, jpeg: bytes) -> None:
        """Save a finished poster under a path from poster_path_for()."""
        self._write(target, lambda stream: stream.write(jpeg))

    def _write(self, target: str, save: Callable[[BinaryIO], object]) -> None:
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.directory, suffix=TEMP_SUFFIX)
        try:
            with os.fdopen(fd, "wb") as stream:
                save(stream)
            os.replace(temporary, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise

    def prune(self) -> int:
        """Delete the least recently used thumbnails; returns how many."""
        thumbnails: list[tuple[int, int, str]] = []
        stale_before = time.time() - STALE_TEMP_SECONDS
        try:
            entries = list(os.scandir(self.directory))
        except OSError:
            return 0
        for entry in entries:
            with contextlib.suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                if entry.name.endswith(".jpg"):
                    thumbnails.append((info.st_mtime_ns, info.st_size, entry.path))
                elif entry.name.endswith(TEMP_SUFFIX) and info.st_mtime < stale_before:
                    os.unlink(entry.path)

        total = sum(size for _, size, _ in thumbnails)
        removed = 0
        for _, size, path in sorted(thumbnails):
            if total <= self.max_bytes:
                break
            with contextlib.suppress(OSError):
                os.unlink(path)
                removed += 1
                total -= size
        return removed


def _hashed(key: str) -> str:
    return hashlib.sha256(os.fsencode(key)).hexdigest() + ".jpg"


def _center_crop_box(src_w: int, src_h: int, dst_w: int, dst_h: int) -> tuple[float, float, float, float]:
    """Compute a centered aspect-preserving crop box equivalent to ImageOps.fit."""
    src_ratio = src_w / src_h
    dst_ratio = dst_w / dst_h
    if src_ratio > dst_ratio:
        crop_w = src_h * dst_ratio
        left = (src_w - crop_w) * 0.5
        return (left, 0.0, left + crop_w, float(src_h))
    crop_h = src_w / dst_ratio
    top = (src_h - crop_h) * 0.5
    return (0.0, top, float(src_w), top + crop_h)


def _apply_exif_transpose(image, orientation: int):
    from PIL import Image

    ops = {
        2: Image.Transpose.FLIP_LEFT_RIGHT,
        3: Image.Transpose.ROTATE_180,
        4: Image.Transpose.FLIP_TOP_BOTTOM,
        5: Image.Transpose.TRANSPOSE,
        6: Image.Transpose.ROTATE_270,
        7: Image.Transpose.TRANSVERSE,
        8: Image.Transpose.ROTATE_90,
    }
    op = ops.get(orientation)
    return image.transpose(op) if op is not None else image


def render_thumbnail(path: str):
    """Return an opaque RGB thumbnail, cropped to fill THUMB_SIZE.

    Uses JPEG draft() + reducing_gap=3.0 box pre-reduction and applies EXIF
    transposition after shrinking to THUMB_SIZE rather than copying full-res pixels.
    """
    from backend.raster import open_raster

    with open_raster(path) as image:
        return _shrink(image)


def render_gif_poster(path: str):
    """Like render_thumbnail(), for the first frame of a GIF."""
    from backend.raster import open_gif

    with open_gif(path) as image:
        return _shrink(image)


def _shrink(image):
    from PIL import Image

    orientation = 1
    with contextlib.suppress(Exception):
        orientation = image.getexif().get(0x0112, 1)
    # A square request keeps enough pixels when EXIF rotation swaps the axes later.
    image.draft("RGB", (max(THUMB_SIZE), max(THUMB_SIZE)))
    image.load()
    target_size = (THUMB_SIZE[1], THUMB_SIZE[0]) if orientation in (5, 6, 7, 8) else THUMB_SIZE
    box = _center_crop_box(image.width, image.height, target_size[0], target_size[1])
    if image.has_transparency_data:
        resized = image.convert("RGBA").resize(
            target_size, Image.Resampling.LANCZOS, box=box, reducing_gap=REDUCING_GAP
        )
        resized = _apply_exif_transpose(resized, orientation)
        canvas = Image.new("RGB", THUMB_SIZE, BACKGROUND)
        canvas.paste(resized, mask=resized.getchannel("A"))
        return canvas
    resized = _to_rgb(image).resize(
        target_size, Image.Resampling.LANCZOS, box=box, reducing_gap=REDUCING_GAP
    )
    return _apply_exif_transpose(resized, orientation)


def _to_rgb(image):
    if image.mode == "RGB":
        return image
    if image.mode.startswith("I;16"):
        # convert("RGB") clips 16-bit greyscale instead of scaling it, giving a white image.
        image = image.convert("I").point(lambda value: value / 256).convert("L")
    return image.convert("RGB")


def _serve_worker(cache_dir: str) -> None:
    cache = ThumbnailCache(cache_dir)
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            if req["kind"] == STILL:
                thumb = cache.get_or_create(req["path"], req["mtime_ns"], req["size_bytes"])
            else:
                thumb = cache.get_or_create_gif_poster(tuple(req["source_key"]))
            answer = {"thumb": thumb, "error": None}
        except Exception as failure:
            answer = {"thumb": "", "error": str(failure) or type(failure).__name__}
        try:
            sys.stdout.buffer.write(json.dumps(answer, ensure_ascii=True).encode("ascii") + b"\n")
            sys.stdout.buffer.flush()
        except BrokenPipeError:
            return


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        _serve_worker(sys.argv[2])
