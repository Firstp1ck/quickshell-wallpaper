"""On-disk thumbnail cache."""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
import time

from PIL import Image, ImageOps

from backend.raster import open_raster

THUMB_VERSION = 1
THUMB_SIZE = (480, 270)
JPEG_QUALITY = 82
BACKGROUND = (17, 17, 27)
MAX_CACHE_BYTES = 256 * 1024 * 1024
TEMP_SUFFIX = ".tmp"
STALE_TEMP_SECONDS = 3600


def default_cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "quickshell-wallpaper", "thumbs")


class ThumbnailCache:
    """Creates thumbnails and keeps the cache below ``max_bytes``."""

    def __init__(self, directory: str | None = None, max_bytes: int = MAX_CACHE_BYTES):
        self.directory = directory or default_cache_dir()
        self.max_bytes = max_bytes

    def path_for(self, canonical_path: str, mtime_ns: int, size: int) -> str:
        width, height = THUMB_SIZE
        key = f"v{THUMB_VERSION}|{canonical_path}|{mtime_ns}|{size}|{width}x{height}"
        return os.path.join(self.directory, hashlib.sha256(os.fsencode(key)).hexdigest() + ".jpg")

    def get_or_create(self, canonical_path: str, mtime_ns: int, size: int) -> str:
        """Return the thumbnail path. Raises if the image cannot be decoded."""
        target = self.path_for(canonical_path, mtime_ns, size)
        try:
            # prune() evicts by mtime, so a hit has to count as recent use.
            os.utime(target)
            return target
        except FileNotFoundError:
            pass
        thumbnail = render_thumbnail(canonical_path)
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.directory, suffix=TEMP_SUFFIX)
        try:
            with os.fdopen(fd, "wb") as stream:
                thumbnail.save(stream, format="JPEG", quality=JPEG_QUALITY)
            os.replace(temporary, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise
        return target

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


def render_thumbnail(path: str) -> Image.Image:
    """Return an opaque RGB thumbnail, cropped to fill THUMB_SIZE."""
    with open_raster(path) as image:
        # A square request keeps enough pixels when EXIF rotation swaps the axes later.
        image.draft("RGB", (max(THUMB_SIZE), max(THUMB_SIZE)))
        image.load()
        ImageOps.exif_transpose(image, in_place=True)
        if image.has_transparency_data:
            resized = ImageOps.fit(image.convert("RGBA"), THUMB_SIZE, Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", THUMB_SIZE, BACKGROUND)
            canvas.paste(resized, mask=resized.getchannel("A"))
            return canvas
        return ImageOps.fit(_to_rgb(image), THUMB_SIZE, Image.Resampling.LANCZOS)


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode.startswith("I;16"):
        # convert("RGB") clips 16-bit greyscale instead of scaling it, giving a white image.
        image = image.convert("I").point(lambda value: value / 256).convert("L")
    return image.convert("RGB")
