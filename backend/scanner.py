"""Folder resolution and incremental wallpaper scanning."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from urllib.parse import quote

from backend.image_header import parse_exif_orientation, read_gif_header
from backend.media import (
    CORRUPT,
    GIF,
    MOTION_EXTENSIONS,
    READY,
    SQUARE_PIXELS,
    STILL,
    UNAVAILABLE,
    FileChangedError,
    FileKey,
    MediaCache,
    MediaInfo,
    check_unchanged,
    file_key,
    media_kind,
)
from backend.raster import WallpaperValidationError, check_pixel_cap, open_regular, read_header

# Stills only: callers such as the random command must not pick motion by accident.
EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
CHUNK_SIZE = 50
ULTRAWIDE_ASPECT = 2.1
FOLDER_ENV = "QUICKSHELL_WALLPAPER_DIR"
DEFAULT_FOLDERS = ("~/Bilder/02_Bilder/WallPaper", "~/Pictures/Wallpapers", "~/Pictures")
ROTATED_ORIENTATIONS = (5, 6, 7, 8)
METADATA_CACHE_LIMIT = 4096


class ScanError(Exception):
    """The requested folder itself cannot be scanned."""


@dataclass(frozen=True)
class FoundFile:
    path: str
    discovered_path: str


@dataclass(frozen=True)
class WallpaperItem:
    """One scan row; to_dict() is the ``scan_chunk`` item contract."""

    path: str
    display_name: str
    rel_path: str
    width: int
    height: int
    size_bytes: int
    mtime_ns: int
    aspect: float
    orientation: str
    corrupt: bool
    thumb_url: str = ""
    media_kind: str = STILL
    metadata_state: str = READY
    media_error: str = ""
    duration_ms: int = 0
    rotation: int = 0
    mirrored: bool = False
    sample_aspect: str = SQUARE_PIXELS
    # Identifies the listed GIF or video for the jobs that follow; not part of the row.
    source_key: FileKey | None = field(default=None, repr=False)

    def to_dict(self) -> dict:
        row = asdict(self)
        del row["source_key"]
        return row


@dataclass
class ScanSummary:
    total: int = 0
    corrupt: int = 0
    duplicates: int = 0
    unreadable_dirs: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def file_url(path: str) -> str:
    segments = os.fsencode(path).split(b"/")
    return "file://" + "/".join(quote(segment, safe="") for segment in segments)


def shorten_home(path: str) -> str:
    home = os.path.expanduser("~")
    if path == home or path.startswith(home.rstrip("/") + "/"):
        return "~" + path[len(home.rstrip("/")) :]
    return path


def resolve_folder(prefs_folder: str | None, env: Mapping[str, str] = os.environ) -> str:
    """Return the first existing folder of the default chain.

    If none exists, returns the most specific configured one so the resulting
    error names the folder the user asked for.
    """
    chain = [path for path in (env.get(FOLDER_ENV), prefs_folder, *DEFAULT_FOLDERS) if path]
    folders = [os.path.abspath(os.path.expanduser(path)) for path in chain]
    return next((folder for folder in folders if os.path.isdir(folder)), folders[0])


def check_folder(folder: str) -> str:
    """Return the absolute folder path, or raise ScanError if it is unusable."""
    if "\0" in folder:
        raise ScanError("Folder path contains a NUL character")
    path = os.path.abspath(os.path.expanduser(folder))
    try:
        with os.scandir(path):
            return path
    except OSError as error:
        raise ScanError(f"Cannot open folder {shorten_home(path)}: {error.strerror}") from error


def find_files(
    folder: str,
    subfolders: bool,
    is_cancelled: Callable[[], bool] = lambda: False,
    summary: ScanSummary | None = None,
    include_motion: bool = False,
) -> Iterator[FoundFile]:
    """Yield each supported file once, in a deterministic sorted order.

    GIFs and videos are only listed with ``include_motion``, also when a link
    gives them the name of a still.

    Directory symlinks are followed. A directory is entered once per device and
    inode, and a file reachable under several names keeps its first one.
    """
    summary = summary if summary is not None else ScanSummary()
    extensions = EXTENSIONS + MOTION_EXTENSIONS if include_motion else EXTENSIONS
    seen_dirs: set[tuple[int, int]] = set()
    seen_files: set[str] = set()
    pending = [folder]
    while pending and not is_cancelled():
        directory = pending.pop()
        try:
            info = os.stat(directory)
            if (info.st_dev, info.st_ino) in seen_dirs:
                continue
            seen_dirs.add((info.st_dev, info.st_ino))
            with os.scandir(directory) as entries:
                listing = sorted(entries, key=lambda entry: (entry.name.casefold(), entry.name))
        except OSError as error:
            if directory == folder:
                raise ScanError(
                    f"Cannot open folder {shorten_home(folder)}: {error.strerror}"
                ) from error
            summary.unreadable_dirs += 1
            continue

        children: list[str] = []
        for entry in listing:
            if is_cancelled():
                return
            try:
                if entry.is_dir():
                    children.append(entry.path)
                    continue
                if not entry.name.lower().endswith(extensions) or not entry.is_file():
                    continue
                canonical = os.path.realpath(entry.path)
            except OSError:
                continue
            if not include_motion and media_kind(canonical) != STILL:
                continue
            if canonical in seen_files:
                summary.duplicates += 1
                continue
            seen_files.add(canonical)
            yield FoundFile(canonical, entry.path)
        if subfolders:
            pending.extend(reversed(children))


def scan_folder(
    folder: str,
    subfolders: bool,
    emit_chunk: Callable[[list[WallpaperItem]], None],
    is_cancelled: Callable[[], bool] = lambda: False,
    chunk_size: int = CHUNK_SIZE,
    metadata_cache: dict[tuple[str, int, int, int, int, int], tuple[int, int, bool]] | None = None,
    include_motion: bool = False,
    media_cache: MediaCache | None = None,
) -> ScanSummary | None:
    """Scan ``folder`` and emit item batches. Returns None when cancelled.

    Videos are not probed here. Without a result in ``media_cache`` their items
    are ``pending``.
    """
    summary = ScanSummary()
    chunk: list[WallpaperItem] = []
    for found in find_files(folder, subfolders, is_cancelled, summary, include_motion):
        item = read_item(found, folder, metadata_cache, media_cache)
        if item is None:
            continue
        summary.total += 1
        summary.corrupt += item.corrupt
        chunk.append(item)
        if len(chunk) == chunk_size:
            emit_chunk(chunk)
            chunk = []
    if is_cancelled():
        return None
    if chunk:
        emit_chunk(chunk)
    return summary


def read_item(
    found: FoundFile,
    folder: str,
    metadata_cache: dict[tuple[str, int, int, int, int, int], tuple[int, int, bool]] | None = None,
    media_cache: MediaCache | None = None,
) -> WallpaperItem | None:
    """Read one file's metadata; None if it vanished since it was listed."""
    try:
        info = os.stat(found.path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    cache_key = file_key(found.path, info)
    kind = media_kind(found.path)
    if kind != STILL:
        return WallpaperItem(
            path=found.path,
            display_name=os.path.basename(found.discovered_path),
            rel_path=os.path.relpath(found.discovered_path, folder),
            size_bytes=info.st_size,
            mtime_ns=info.st_mtime_ns,
            media_kind=kind,
            source_key=cache_key,
            **media_fields(_known_media(found.path, kind, cache_key, media_cache)),
        )
    cached = metadata_cache.get(cache_key) if metadata_cache is not None else None
    if cached is not None:
        width, height, corrupt = cached
    else:
        try:
            width, height = read_dimensions(found.path)
            corrupt = width <= 0 or height <= 0
        # Decoders raise many unrelated types for bad headers; one file must not end the scan.
        except Exception:
            width, height, corrupt = 0, 0, True
        if metadata_cache is not None:
            if len(metadata_cache) >= METADATA_CACHE_LIMIT:
                metadata_cache.clear()
            metadata_cache[cache_key] = (width, height, corrupt)
    aspect = 0.0 if corrupt else round(width / height, 4)
    return WallpaperItem(
        path=found.path,
        display_name=os.path.basename(found.discovered_path),
        rel_path=os.path.relpath(found.discovered_path, folder),
        width=width,
        height=height,
        size_bytes=info.st_size,
        mtime_ns=info.st_mtime_ns,
        aspect=aspect,
        orientation=classify_orientation(aspect),
        corrupt=corrupt,
        metadata_state=CORRUPT if corrupt else READY,
    )


def _known_media(
    path: str, kind: str, cache_key: FileKey, media_cache: MediaCache | None
) -> MediaInfo:
    """Return what is known without starting a process."""
    known = media_cache.get(cache_key) if media_cache is not None else None
    if known is not None:
        return known
    if kind != GIF:
        return MediaInfo()
    try:
        with open_regular(path) as stream:
            width, height, sample_aspect = read_gif_header(stream)
        try:
            check_pixel_cap(width, height)
            too_large = ""
        except WallpaperValidationError as error:
            too_large = str(error)
        known = MediaInfo(READY, width, height, sample_aspect=sample_aspect, error=too_large)
    except OSError as error:
        return MediaInfo(UNAVAILABLE, error=f"Cannot open the GIF: {error.strerror}")
    except ValueError as error:
        known = MediaInfo(CORRUPT, error=f"Cannot read the GIF: {error}")
    try:
        check_unchanged(cache_key)
    except FileChangedError as error:
        return MediaInfo(UNAVAILABLE, error=str(error))
    if media_cache is not None:
        media_cache.put(cache_key, known)
    return known


def media_fields(info: MediaInfo) -> dict:
    """Return the item fields that ``media_ready`` delivers later for a pending video."""
    aspect = round(info.width / info.height, 4) if info.height else 0.0
    return {
        "width": info.width,
        "height": info.height,
        "aspect": aspect,
        "orientation": classify_orientation(aspect),
        "corrupt": info.state == CORRUPT,
        "metadata_state": info.state,
        "media_error": info.error,
        "duration_ms": info.duration_ms,
        "rotation": info.rotation,
        "mirrored": info.mirrored,
        "sample_aspect": info.sample_aspect,
    }


def classify_orientation(aspect: float) -> str:
    if aspect <= 0:
        return "unknown"
    if aspect >= ULTRAWIDE_ASPECT:
        return "ultrawide"
    return "portrait" if aspect < 1 else "landscape"


def read_dimensions(path: str) -> tuple[int, int]:
    """Return the displayed size from the header, honouring EXIF rotation."""
    header = read_header(path)
    if _exif_orientation(header.exif) in ROTATED_ORIENTATIONS:
        return header.height, header.width
    return header.width, header.height


def _exif_orientation(data: bytes) -> int:
    if not data:
        return 1
    return parse_exif_orientation(data)
