"""What motion clients and the motion supervisor agree on.

This covers the renderer's command line and IPC, the runtime directory of one
Hyprland session, and the one-line JSON messages on the control socket.

The reply to a start or stop has the fields of a status reply, and ``errors`` by
monitor. ``previous`` lists what played on the monitors concerned right before
the change, as ``monitor``, ``path``, ``kind`` and ``fit_mode``. It includes one
that an earlier stop could not remove, but none that ended by itself or never
passed its checks. ``running`` can list those while their layer remains, with
``accepted`` set to false. For an ``unsettled`` monitor ``previous`` is the better
evidence, because it is read under the lock of the change, but it is lost with the
reply. An older supervisor sends neither field, so their absence means unknown.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import socket
import stat
import time
from dataclasses import dataclass

# Shared, so that every coordination file is refused in the same unsafe directories.
from backend.hyprpaper import _runtime_dir
from backend.raster import WallpaperError

# Raise this when a start request changes its meaning. Status and stop must stay compatible.
PROTOCOL = 2
MAX_MESSAGE = 1 << 20

RENDERER = "gslapper-qsw"
CAPABILITIES_FLAG = "--qsw-capabilities"
CAPABILITY = b"qsw-exact-v1\n"
FIT_OPTIONS = {"cover": "no-audio loop fill", "contain": "no-audio loop panscan=1.0"}
BOTTOM_LEVEL = "1"

LAUNCH_SECONDS = 7.0
STOP_SECONDS = 3.0
MAX_STAGED = 2
SUPERVISOR_START_SECONDS = 3.0

# sockaddr_un holds 108 bytes with the final NUL.
MAX_SOCKET_PATH = 107
CONTROL_NAME = "control"
LOCK_NAME = "lock"
LAUNCH_PREFIX = "l"
LONGEST_LAUNCH_SOCKET = f"{LAUNCH_PREFIX}9999999/notify"
POLL_SECONDS = 0.05


class MotionError(WallpaperError):
    """An animation could not be started, stopped or observed."""


# Renderer -------------------------------------------------------------------


def query_reply(uri: str) -> bytes:
    """What the renderer answers to ``query`` while it plays ``uri``."""
    return f"STATUS: playing video {uri}\n".encode()


# The renderer formats its answer into 512 bytes including a NUL. A longer one loses its end,
# so it could no longer be told from the answer for another file.
MAX_URI_BYTES = 511 - len(query_reply(""))


def renderer_command(
    renderer: str, ipc_path: str, monitor: str, uri: str, fit_mode: str
) -> list[str]:
    return [
        renderer, "--qsw-exact", "--systemd", "--no-save-state", "-r", "30", "-l", "bottom",
        "-o", FIT_OPTIONS[fit_mode], "-I", ipc_path, monitor, uri,
    ]  # fmt: skip


def check_connector(name: object) -> str:
    """Return a connector name that cannot be read as an option or a wildcard."""
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[^\s*\x00-\x1f-][^\s*\x00-\x1f]*", name)
        or name.lower() == "all"
    ):
        raise MotionError(f"Not a monitor name: {name!r}")
    return name


# Session --------------------------------------------------------------------


@dataclass(frozen=True)
class Session:
    """Runtime paths of one Hyprland instance and Wayland display."""

    directory: str
    hyprland_requests: str
    hyprland_events: str

    @classmethod
    def from_environment(cls) -> Session:
        runtime = _runtime_dir()
        instance = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        display = os.environ.get("WAYLAND_DISPLAY", "")
        if not instance or "/" in instance or not display:
            raise MotionError("Animated wallpapers need a running Hyprland session")
        digest = hashlib.sha256(os.fsencode(f"{display}\0{instance}")).hexdigest()[:12]
        hyprland = os.path.join(runtime, "hypr", instance)
        session = cls(
            os.path.join(runtime, f"qsw-motion-{digest}"),
            os.path.join(hyprland, ".socket.sock"),
            os.path.join(hyprland, ".socket2.sock"),
        )
        longest = os.path.join(session.directory, LONGEST_LAUNCH_SOCKET)
        for path in (longest, session.hyprland_events):
            if len(os.fsencode(path)) > MAX_SOCKET_PATH:
                raise MotionError(f"XDG_RUNTIME_DIR is too long for a socket: {path}")
        return session

    @property
    def control(self) -> str:
        return os.path.join(self.directory, CONTROL_NAME)

    @property
    def lock(self) -> str:
        return os.path.join(self.directory, LOCK_NAME)

    def make_directory(self) -> None:
        with contextlib.suppress(FileExistsError):
            os.mkdir(self.directory, 0o700)
        self.check_directory()

    def check_directory(self) -> None:
        """Raise MotionError if others could have put something here."""
        info = os.lstat(self.directory)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise MotionError(f"Not a private directory of this user: {self.directory}")

    def try_lock(self) -> int | None:
        """Take the lock a supervisor holds for its whole life, or return None."""
        try:
            self.make_directory()
            fd = self._open_lock(os.O_RDWR | os.O_CREAT)
        except FileNotFoundError:
            # An ending supervisor removed the directory in between.
            return None
        locked = False
        try:
            # An ending supervisor may have removed this file before it released the lock.
            locked = self._flock(fd, fcntl.LOCK_EX) and os.path.samestat(
                os.fstat(fd), os.lstat(self.lock)
            )
        except FileNotFoundError:
            pass
        finally:
            if not locked:
                os.close(fd)
        return fd if locked else None

    def _open_lock(self, flags: int) -> int:
        """Open the lock without waiting. Raises FileNotFoundError, or MotionError if unusable."""
        try:
            # Without O_NONBLOCK, opening a FIFO waits for its other end.
            fd = os.open(
                self.lock, flags | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
            )
        except FileNotFoundError:
            raise
        except OSError as error:
            raise MotionError(f"Cannot check {self.lock}: {error.strerror}") from error
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise MotionError(f"Cannot check {self.lock}: Not a regular file")
        return fd

    def _flock(self, fd: int, kind: int) -> bool:
        """Lock without waiting. Returns False if another process holds it."""
        try:
            fcntl.flock(fd, kind | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        except OSError as error:
            raise MotionError(f"Cannot check {self.lock}: {error.strerror}") from error
        return True

    def is_supervised(self) -> bool:
        """Whether a supervisor process exists, even one that does not answer."""
        try:
            fd = self._open_lock(os.O_RDONLY)
        except FileNotFoundError:
            return False
        try:
            return not self._flock(fd, fcntl.LOCK_SH)
        finally:
            os.close(fd)

    def connect(self, deadline: float) -> socket.socket | None:
        """Connect to the supervisor, or return None if there is none.

        Raises MotionError if one exists but accepts no connection in time, or if
        the directory is unsafe, because anyone could answer there.
        """
        while True:
            try:
                self.check_directory()
            except FileNotFoundError:
                return None
            except OSError as error:
                raise MotionError(f"Cannot check {self.directory}: {error.strerror}") from error
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connection.settimeout(max(POLL_SECONDS, deadline - time.monotonic()))
            try:
                connection.connect(self.control)
                return connection
            except (FileNotFoundError, ConnectionRefusedError):
                connection.close()
            except OSError as error:
                connection.close()
                raise MotionError(f"Cannot reach the animation process: {error}") from error
            if not self.is_supervised():
                return None
            if time.monotonic() >= deadline:
                raise MotionError("The animation process does not answer")
            time.sleep(POLL_SECONDS)


def encode(message: dict) -> bytes:
    # ASCII output carries undecodable file names as escaped surrogates.
    return json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n"
