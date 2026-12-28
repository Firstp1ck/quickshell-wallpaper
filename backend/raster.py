"""Raster validation: pixel cap, full decode, and a decoder process with a time limit.

``python3 -m backend.raster`` is that decoder process. It reads one JSON path
per line and answers each with ``{"size": [w, h]}`` or ``{"error": text}``.
With ``--gif <path>`` it checks that one GIF instead and exits.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import select
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from typing import BinaryIO

from backend.image_header import ImageHeader, read_gif_header, read_image_header

MAX_PIXELS = 100_000_000
RASTER_FORMATS = ("PNG", "JPEG", "WEBP", "BMP")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DECODER_COMMAND = (sys.executable, "-B", "-m", "backend.raster")
DECODER_EXIT_TIMEOUT = 0.5
# Keeps an answer below PIPE_BUF, so it always arrives in one piece.
MAX_ERROR_CHARS = 300


def _pillow_image():
    from PIL import Image

    # Second line of defence behind check_pixel_cap(), for files that only Pillow recognizes.
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    return Image


class WallpaperError(Exception):
    """A failure whose message can be shown to the user as is."""


class WallpaperValidationError(WallpaperError):
    """The requested path, fit mode or image cannot be applied."""


class ApplyDeadlineError(WallpaperError):
    """The time limit of the apply was reached before anything was sent."""


def check_pixel_cap(width: int, height: int) -> None:
    if width * height > MAX_PIXELS:
        raise WallpaperValidationError(
            f"Image is too large: {width}×{height} exceeds {MAX_PIXELS // 1_000_000} megapixels"
        )


def open_regular(path: str) -> BinaryIO:
    """Open a regular file for reading; raises OSError for anything else.

    A plain open() waits for a writer when a FIFO has taken the file's place,
    out of reach of any timeout.
    """
    stream = open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK))
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise OSError(errno.EINVAL, "Not a regular file", path)
    return stream


@contextlib.contextmanager
def open_raster(path: str) -> Iterator[object]:
    """Open a supported image that is within the pixel cap, without decoding it.

    Restricting the formats keeps a mislabelled file from reaching Pillow
    decoders that hyprpaper has no counterpart for, such as EPS.
    """
    Image = _pillow_image()
    with open_regular(path) as stream:
        header = read_image_header(stream)
        if header:
            check_pixel_cap(header.width, header.height)
        with Image.open(stream, formats=RASTER_FORMATS) as image:
            check_pixel_cap(*image.size)
            yield image


@contextlib.contextmanager
def open_gif(path: str) -> Iterator[object]:
    """Open a GIF at its first frame, within the pixel cap and without decoding it."""
    Image = _pillow_image()
    with open_regular(path) as stream:
        check_pixel_cap(*read_gif_header(stream)[:2])
        stream.seek(0)
        with Image.open(stream, formats=("GIF",)) as image:
            # A frame may reach beyond the size in the header.
            check_pixel_cap(*image.size)
            yield image


def read_header(path: str) -> ImageHeader:
    """Return the header of an image of any size, without decoding it."""
    with open_regular(path) as stream:
        header = read_image_header(stream)
        if header:
            return header
        Image = _pillow_image()
        with Image.open(stream, formats=RASTER_FORMATS) as image:
            return ImageHeader(*image.size, image.info.get("exif", b""))


def validate_raster_image(canonical_path: str) -> tuple[int, int]:
    """Fully decode the image and return its stored ``(width, height)``."""
    try:
        with open_raster(canonical_path) as image:
            size = image.size
            image.load()
            return size
    except WallpaperValidationError:
        raise
    # Decoders raise many unrelated types (SyntaxError, struct.error, ...) for bad data.
    except Exception as error:
        name = os.path.basename(canonical_path)
        raise WallpaperValidationError(f"Cannot decode image {name}: {error}") from error


def validate_gif(canonical_path: str) -> dict:
    """Decode the first frame and, if there is one, the second.

    Later frames are not decoded. Raises WallpaperValidationError.
    """
    try:
        with open_regular(canonical_path) as stream:
            sample_aspect = read_gif_header(stream)[2]
        with open_gif(canonical_path) as image:
            size = image.size
            image.load()
            animated = image.is_animated
            if animated:
                image.seek(1)
                check_pixel_cap(*image.size)
                image.load()
            return {"size": size, "animated": animated, "sample_aspect": sample_aspect}
    except WallpaperValidationError:
        raise
    except Exception as error:
        name = os.path.basename(canonical_path)
        raise WallpaperValidationError(f"Cannot decode GIF {name}: {error}") from error


class RasterDecoder:
    """Runs validate_raster_image() in a process that is killed on timeout.

    A thread would not do: it cannot be stopped, so an abandoned decode would
    keep its memory and could hold up the exit of the CLI. The process starts
    on first use and serves until the ``with`` block ends.
    """

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> RasterDecoder:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop()

    def validate(self, canonical_path: str, timeout: float) -> None:
        """Raise WallpaperValidationError for an unusable image.

        Raises ApplyDeadlineError if there is no answer within ``timeout``.
        """
        name = os.path.basename(canonical_path)
        deadline = time.monotonic() + timeout
        if timeout <= 0:
            raise ApplyDeadlineError(f"No time was left to check {name}")
        try:
            process = self._process or self._start()
            # ASCII output carries undecodable file names as escaped surrogates.
            process.stdin.write(json.dumps(canonical_path).encode("ascii") + b"\n")
            # Reserve time for killing a wedged decoder so total time stays within timeout.
            kill_margin = min(DECODER_EXIT_TIMEOUT, timeout * 0.25)
            remaining = max(0.0, deadline - kill_margin - time.monotonic())
            if not select.select([process.stdout], [], [], remaining)[0]:
                self._stop(max(0.0, deadline - time.monotonic()))
                raise ApplyDeadlineError(f"Decoding {name} took too long")
            answer = process.stdout.readline()
        except BrokenPipeError:
            answer = b""
        except OSError as error:
            raise WallpaperError(f"Could not run the image decoder: {error}") from error
        if not answer:
            # For example killed by the kernel for its memory use; the next file gets a new one.
            self._stop(max(0.0, deadline - time.monotonic()))
            raise WallpaperValidationError(f"Cannot decode image {name}: the decoder crashed")
        if message := json.loads(answer).get("error"):
            raise WallpaperValidationError(message)

    def _start(self) -> subprocess.Popen[bytes]:
        self._process = subprocess.Popen(
            DECODER_COMMAND,
            cwd=PROJECT_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
            start_new_session=True,
        )
        return self._process

    def _stop(self, wait_timeout: float = DECODER_EXIT_TIMEOUT) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        process.kill()
        process.stdin.close()
        process.stdout.close()
        # A process stuck in the kernel, such as on a dead network mount, must not block us.
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(max(0.0, min(DECODER_EXIT_TIMEOUT, wait_timeout)))


def _serve() -> None:
    for line in sys.stdin.buffer:
        try:
            answer = {"size": validate_raster_image(json.loads(line))}
        except WallpaperValidationError as error:
            answer = {"error": str(error)[:MAX_ERROR_CHARS]}
        try:
            sys.stdout.buffer.write(json.dumps(answer).encode("ascii") + b"\n")
            sys.stdout.buffer.flush()
        except BrokenPipeError:
            return


def _check_gif(path: str) -> None:
    try:
        answer = validate_gif(path)
    except WallpaperValidationError as error:
        answer = {"error": str(error)[:MAX_ERROR_CHARS]}
    print(json.dumps(answer))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--gif":
        _check_gif(sys.argv[2])
    else:
        _serve()
