"""Kinds of wallpaper media, and bounded probing of local videos with host tools.

``ffprobe`` and ``ffmpeg`` are optional. Everything here keeps three outcomes
apart: the file is fine, the file is unusable, and nothing can be said about it
(a missing tool, a timeout). Only the first two are facts about the file.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from backend.raster import (
    MAX_ERROR_CHARS,
    PROJECT_ROOT,
    ApplyDeadlineError,
    WallpaperError,
    WallpaperValidationError,
    open_regular,
)

STILL, GIF, VIDEO = "still", "gif", "video"
GIF_EXTENSIONS = (".gif",)
VIDEO_EXTENSIONS = (".mp4", ".webm", ".mkv", ".mov")
MOTION_EXTENSIONS = GIF_EXTENSIONS + VIDEO_EXTENSIONS

PENDING, READY, UNAVAILABLE, CORRUPT = "pending", "ready", "unavailable", "corrupt"
SQUARE_PIXELS = "1:1"

# Fits 8K UHD (7680×4320) and 8K DCI (8192×4320). A player keeps several decoded frames.
MAX_VIDEO_PIXELS = 36_000_000
PROBE_TIMEOUT = 8.0
POSTER_TIMEOUT = 10.0
MAX_PROBE_OUTPUT = 256 * 1024
MAX_POSTER_OUTPUT = 2 * 1024 * 1024
MAX_STDERR = 16 * 1024
TOOL_EXIT_TIMEOUT = 0.5
CANCEL_POLL_SECONDS = 0.05
EXIT_POLL_SECONDS = 0.005
# One packet is not enough where the file starts in the middle of a group of pictures.
PROBE_PACKETS = 16
MEDIA_CACHE_LIMIT = 16384

# A playlist or an image sequence renamed to .mp4 could make the tools open other files.
INPUT_LIMITS = (
    "-protocol_whitelist", "file",
    "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
    "-threads", "1",
)
PROBE_ENTRIES = (
    "stream=index,codec_name,codec_tag_string,width,height,coded_width"
    ",sample_aspect_ratio,duration"
    ":stream_side_data=rotation,displaymatrix:format=duration:frame=width"
)
TOO_LARGE = re.compile(r"Picture size (\d+)x(\d+) exceeds specified max pixel count")

FileKey = tuple[str, int, int, int, int, int]


class MediaUnavailableError(WallpaperValidationError):
    """The file could not be checked, which says nothing about the file itself."""


class FileChangedError(MediaUnavailableError):
    """The path no longer holds the file that was listed."""


class ToolTimeoutError(WallpaperError):
    """A host tool did not finish in time and was killed."""


class CancelledJobError(Exception):
    """The caller no longer wants the result."""


@dataclass(frozen=True)
class MediaInfo:
    """What is known about one GIF or video.

    ``width`` and ``height`` are the displayed size, after rotation and pixel
    aspect. ``error`` explains why the file must not be played, also for a
    readable file such as one with too many pixels.
    """

    state: str = PENDING
    width: int = 0
    height: int = 0
    duration_ms: int = 0
    rotation: int = 0
    mirrored: bool = False
    sample_aspect: str = SQUARE_PIXELS
    error: str = ""
    stream_index: int = -1

    @property
    def playable(self) -> bool:
        return self.state == READY and not self.error

    @property
    def conclusive(self) -> bool:
        """Whether this stays true until the file changes."""
        return self.state in (READY, CORRUPT)


@dataclass(frozen=True)
class MotionCheck:
    """A file that passed validate_motion(). ``animated`` is None if not determined."""

    kind: str
    info: MediaInfo
    animated: bool | None


@dataclass(frozen=True)
class ToolResult:
    returncode: int
    stdout: bytes
    stderr: bytes


class MediaCache:
    """Conclusive results by file key; shared by the scan and the probe threads."""

    def __init__(self, limit: int = MEDIA_CACHE_LIMIT):
        self._limit = limit
        self._lock = threading.Lock()
        self._entries: dict[FileKey, MediaInfo] = {}

    def get(self, key: FileKey) -> MediaInfo | None:
        with self._lock:
            return self._entries.get(key)

    def put(self, key: FileKey, info: MediaInfo) -> None:
        if not info.conclusive:
            return
        with self._lock:
            self._entries.pop(key, None)
            while len(self._entries) >= self._limit:
                del self._entries[next(iter(self._entries))]
            self._entries[key] = info


def media_kind(path: str) -> str:
    name = path.lower()
    if name.endswith(GIF_EXTENSIONS):
        return GIF
    return VIDEO if name.endswith(VIDEO_EXTENSIONS) else STILL


def file_key(path: str, info: os.stat_result) -> FileKey:
    return (path, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)


def check_unchanged(key: FileKey) -> None:
    """Raise FileChangedError unless the path still holds the file ``key`` was made from."""
    path = key[0]
    try:
        if file_key(path, os.stat(path)) == key:
            return
    except OSError as error:
        raise FileChangedError(f"Cannot open the file: {error.strerror}") from error
    raise FileChangedError("The file changed after it was listed")


# Host tools -----------------------------------------------------------------


def _never() -> bool:
    return False


def run_tool(
    command: Sequence[str],
    timeout: float,
    max_output: int,
    is_cancelled: Callable[[], bool] = _never,
    cwd: str | None = None,
) -> ToolResult:
    """Run a command to its end; neither it nor its process group outlives this call.

    Raises ToolTimeoutError, CancelledJobError, or WallpaperError if the command
    cannot start or writes more than ``max_output`` bytes. Only the end of a
    long stderr is kept.
    """
    name = os.path.basename(command[0])
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=True,
        )
    except OSError as error:
        raise WallpaperError(f"Could not run {name}: {error.strerror or error}") from error

    def wait_seconds() -> float:
        if is_cancelled():
            raise CancelledJobError
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ToolTimeoutError(f"{name} took too long")
        return min(CANCEL_POLL_SECONDS, remaining)

    output, errors = bytearray(), bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, output)
            selector.register(process.stderr, selectors.EVENT_READ, errors)
            while selector.get_map():
                for key, _ in selector.select(wait_seconds()):
                    data = os.read(key.fd, 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    key.data.extend(data)
                    if len(output) > max_output:
                        raise WallpaperError(f"{name} returned too much data")
                    del errors[:-MAX_STDERR]
        while not _has_exited(process.pid):
            time.sleep(min(EXIT_POLL_SECONDS, wait_seconds()))
    finally:
        # A tool may be a wrapper script whose children outlive it. Only an unreaped
        # leader guarantees that the group id was not given to another process.
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
        # A process stuck in the kernel, such as on a dead network mount, must not block us.
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(TOOL_EXIT_TIMEOUT)
        process.stdout.close()
        process.stderr.close()
    return ToolResult(process.returncode, bytes(output), bytes(errors))


def _has_exited(pid: int) -> bool:
    """Whether a child has ended, leaving it unreaped."""
    try:
        return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None
    except ChildProcessError:
        # The kernel reaps children itself if the parent process ignores SIGCHLD.
        return True


def _find_tool(name: str, purpose: str) -> str:
    tool = shutil.which(name)
    if tool is None:
        raise MediaUnavailableError(f"Install ffmpeg to {purpose}: {name} was not found")
    return tool


def _reason(result: ToolResult, path: str) -> str:
    """The last line a tool wrote to stderr, without the path."""
    lines = os.fsdecode(result.stderr).replace(f"file:{path}: ", "").split("\n")
    text = next((line.strip() for line in reversed(lines) if line.strip()), "no video data")
    return text[:MAX_ERROR_CHARS]


# Videos ---------------------------------------------------------------------


def probe_video(
    path: str, timeout: float = PROBE_TIMEOUT, is_cancelled: Callable[[], bool] = _never
) -> MediaInfo:
    """Read a video's metadata and decode its first frame.

    Never raises for a bad file or a missing tool; the result's ``state`` tells.
    Only the start of the file is decoded, so later damage stays unnoticed.
    Raises CancelledJobError.
    """
    try:
        return _probe(path, timeout, is_cancelled)
    except WallpaperError as error:
        return MediaInfo(UNAVAILABLE, error=str(error))


def _probe(path: str, timeout: float, is_cancelled: Callable[[], bool]) -> MediaInfo:
    try:
        # ffprobe reports an unreadable file like a damaged one.
        open_regular(path).close()
    except OSError as error:
        raise MediaUnavailableError(f"Cannot open the video: {error.strerror}") from error
    command = (
        _find_tool("ffprobe", "check videos"), "-v", "error", *INPUT_LIMITS,
        "-max_pixels", str(MAX_VIDEO_PIXELS),
        # "V" leaves out attached pictures such as cover art.
        "-select_streams", "V:0", "-read_intervals", f"%+#{PROBE_PACKETS}",
        "-show_entries", PROBE_ENTRIES, "-of", "json=c=1", "-i", f"file:{path}",
    )
    result = run_tool(command, timeout, MAX_PROBE_OUTPUT, is_cancelled)
    if result.returncode < 0:
        raise MediaUnavailableError("ffprobe crashed while reading the video")
    try:
        report = json.loads(result.stdout)
    except ValueError:
        report = {}
    if report.get("streams") == []:
        return MediaInfo(CORRUPT, error="The file has no video stream")
    if not report.get("frames"):
        # ffprobe ends without a report at this limit, so the size is only in the message.
        if too_large := TOO_LARGE.search(os.fsdecode(result.stderr)):
            width, height = (int(side) for side in too_large.groups())
            return MediaInfo(READY, width, height, error=_too_large(width, height))
        # ffprobe reports coded_width only for a stream it has a decoder for. Its warning about
        # a missing one is hidden at this log level and may concern a stream that is not played.
        if report.get("streams") and "coded_width" not in report["streams"][0]:
            stream = report["streams"][0]
            codec = stream.get("codec_name") or stream.get("codec_tag_string") or "unknown"
            # A codec this ffmpeg was built without says nothing about the file.
            return MediaInfo(
                UNAVAILABLE, error=f"The installed ffmpeg cannot decode this video's codec ({codec})"
            )
        return MediaInfo(CORRUPT, error=f"Cannot read the video: {_reason(result, path)}")
    return _describe(report["streams"][0], report.get("format", {}))


def _describe(stream: dict, container: dict) -> MediaInfo:
    width, height = stream.get("width", 0), stream.get("height", 0)
    if width <= 0 or height <= 0:
        return MediaInfo(CORRUPT, error="The video has no picture size")
    sample_aspect = _sample_aspect(stream.get("sample_aspect_ratio", ""))
    across, down = (int(part) for part in sample_aspect.split(":"))
    width = max(1, round(width * across / down))
    rotation, mirrored = 0, False
    for side_data in stream.get("side_data_list", ()):
        if "rotation" in side_data:
            # ffprobe counts counter-clockwise.
            rotation = round(-side_data["rotation"]) % 360
            mirrored = _is_mirrored(side_data.get("displaymatrix", ""))
    if rotation in (90, 270):
        width, height = height, width
    return MediaInfo(
        READY,
        width,
        height,
        duration_ms=_milliseconds(container.get("duration"))
        or _milliseconds(stream.get("duration")),
        rotation=rotation,
        mirrored=mirrored,
        sample_aspect=sample_aspect,
        error=_too_large(width, height) if width * height > MAX_VIDEO_PIXELS else "",
        stream_index=stream["index"],
    )


def _too_large(width: int, height: int) -> str:
    return (
        f"Video is too large: {width}×{height} exceeds {MAX_VIDEO_PIXELS // 1_000_000} megapixels"
    )


def _sample_aspect(text: str) -> str:
    match = re.fullmatch(r"([1-9]\d*):([1-9]\d*)", text)
    if not match:
        # "0:1" and a missing value both mean unknown, which players show as square.
        return SQUARE_PIXELS
    across, down = (int(part) for part in match.groups())
    divisor = math.gcd(across, down)
    return f"{across // divisor}:{down // divisor}"


def _is_mirrored(matrix: str) -> bool:
    rows = [line.partition(":")[2].split() for line in matrix.split("\n") if ":" in line]
    try:
        (a, b), (c, d) = (map(int, row[:2]) for row in rows[:2])
    except ValueError:
        return False
    return a * d - b * c < 0


def _milliseconds(seconds: object) -> int:
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return 0
    return round(value * 1000) if math.isfinite(value) and value > 0 else 0


def render_video_poster(
    path: str,
    info: MediaInfo,
    size: tuple[int, int],
    timeout: float = POSTER_TIMEOUT,
    is_cancelled: Callable[[], bool] = _never,
) -> bytes:
    """Return the first frame as a JPEG cropped to fill ``size``.

    ``info`` must come from probe_video(). Raises WallpaperError or
    CancelledJobError.
    """
    wanted = size[0] / size[1]
    shown = info.width / info.height
    # Cropped first, because an extreme pixel aspect would otherwise blow up the scaled frame.
    across, down = min(1.0, wanted / shown), min(1.0, shown / wanted)
    filters = (
        f"crop=w='max(1,iw*{across:.6f})':h='max(1,ih*{down:.6f})'"
        f",scale={size[0]}:{size[1]}:flags=bicubic,setsar=1"
    )
    command = (
        _find_tool("ffmpeg", "show video previews"), "-nostdin", "-v", "error", *INPUT_LIMITS,
        "-max_pixels", str(MAX_VIDEO_PIXELS), "-i", f"file:{path}",
        "-map", f"0:{info.stream_index}", "-frames:v", "1", "-filter_threads", "1",
        "-vf", filters, "-c:v", "mjpeg", "-q:v", "3", "-threads", "1", "-f", "image2pipe", "pipe:1",
    )
    result = run_tool(command, timeout, MAX_POSTER_OUTPUT, is_cancelled)
    if result.returncode or not result.stdout.startswith(b"\xff\xd8"):
        raise WallpaperValidationError(f"Cannot render a preview: {_reason(result, path)}")
    return result.stdout


# Before playback ------------------------------------------------------------


def validate_motion(
    path: str, timeout: float, is_cancelled: Callable[[], bool] = _never
) -> MotionCheck:
    """Check a canonical GIF or video path right before it is played.

    Decodes the first frame in a separate process that is killed after
    ``timeout`` seconds. Rotation, mirroring and pixel aspect are reported, not
    judged: whether they are supported depends on the renderer.

    Raises MediaUnavailableError if the file cannot be checked, for example
    without ffprobe; its base WallpaperValidationError for an unusable file;
    ApplyDeadlineError when time runs out; CancelledJobError.
    """
    name = os.path.basename(path)
    kind = media_kind(path)
    if kind == STILL:
        raise WallpaperValidationError(f"{name} is not a GIF or a supported video")
    if timeout <= 0:
        raise ApplyDeadlineError(f"No time was left to check {name}")
    # Reserve time for killing a wedged tool so the total stays within timeout.
    budget = timeout - min(TOOL_EXIT_TIMEOUT, timeout * 0.25)
    if kind == GIF:
        return _validate_gif(path, budget, is_cancelled)
    try:
        info = _probe(path, budget, is_cancelled)
    except ToolTimeoutError as error:
        raise ApplyDeadlineError(f"Checking {name} took too long") from error
    except WallpaperError as error:
        raise MediaUnavailableError(f"Cannot check {name}: {error}") from error
    if info.playable:
        return MotionCheck(VIDEO, info, None)
    if info.state == UNAVAILABLE:
        raise MediaUnavailableError(f"Cannot check {name}: {info.error}")
    raise WallpaperValidationError(f"Cannot play {name}: {info.error}")


def _validate_gif(path: str, timeout: float, is_cancelled: Callable[[], bool]) -> MotionCheck:
    name = os.path.basename(path)
    command = (sys.executable, "-B", "-m", "backend.raster", "--gif", path)
    try:
        result = run_tool(command, timeout, MAX_PROBE_OUTPUT, is_cancelled, cwd=PROJECT_ROOT)
    except ToolTimeoutError as error:
        raise ApplyDeadlineError(f"Decoding {name} took too long") from error
    except WallpaperError as error:
        raise MediaUnavailableError(f"Cannot check {name}: {error}") from error
    try:
        answer = json.loads(result.stdout)
    except ValueError as error:
        raise WallpaperValidationError(f"Cannot decode {name}: the decoder crashed") from error
    if message := answer.get("error"):
        raise WallpaperValidationError(message)
    info = MediaInfo(READY, *answer["size"], sample_aspect=answer["sample_aspect"])
    return MotionCheck(GIF, info, answer["animated"])
