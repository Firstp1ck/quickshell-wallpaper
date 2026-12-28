"""hyprpaper adapter: path validation, monitor and wallpaper queries, and the apply lock.

hyprpaper is the only source of truth for the still on each monitor. What is on
screen also depends on animations above it, see backend/coordinator.py.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass

from backend.raster import (  # noqa: F401  (callers use them as hyprpaper's own)
    ApplyDeadlineError,
    RasterDecoder,
    WallpaperError,
    WallpaperValidationError,
)

ALLOWED_FIT_MODES = ("cover", "contain", "tile")
ALL_MONITORS = "all"

CALL_TIMEOUT = 1.5
MIN_DEADLINE = 5.0
DEADLINE_MARGIN = 2.5
LOCK_POLL_INTERVAL = 0.05
LOCK_NAME = "quickshell-wallpaper-apply.lock"


class HyprctlError(WallpaperError):
    """hyprctl was missing, timed out or reported a failure."""


class ApplyLockTimeout(WallpaperError):
    """Another process held the apply lock until our deadline."""


@dataclass(frozen=True)
class Monitor:
    """A connected monitor; ``eff_*`` and ``aspect`` account for rotation."""

    name: str
    focused: bool
    width: int
    height: int
    scale: float
    transform: int
    eff_width: int
    eff_height: int
    aspect: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Assignment:
    path: str
    fit_mode: str


# Seconds for a whole action, by number of monitors and timeout of one hyprctl call.
Limit = Callable[[int, float], float]


class Budget:
    """Overall time limit of one apply, including validation and the lock wait."""

    def __init__(self, call_timeout: float = CALL_TIMEOUT, started: float | None = None):
        self.call_timeout = call_timeout
        self.started = time.monotonic() if started is None else started
        self.deadline = self.started + MIN_DEADLINE
        self.scaled = False
        self.monitor_count = 0
        self.limit: Limit = helper_deadline

    def scale_to(self, monitor_count: int) -> None:
        """Allow time for this many monitors; never shortens the limit."""
        self.monitor_count = max(self.monitor_count, monitor_count)
        limit = self.limit(self.monitor_count, self.call_timeout)
        self.deadline = max(self.deadline, self.started + limit)
        self.scaled = True

    def allow(self, limit: Limit) -> None:
        """Switch to a longer limit once the action turns out to need it."""
        self.limit = limit
        if self.scaled:
            self.scale_to(self.monitor_count)

    def scale_to_connected(self) -> None:
        """Query the monitors, so that decoding and the lock wait get the full limit."""
        self.scale_to(len(get_monitors(self.next_call_timeout())))

    def before_final_query(self) -> float:
        """Seconds usable now while keeping one call for the final listactive."""
        return self.deadline - self.call_timeout - time.monotonic()

    def next_call_timeout(self) -> float:
        remaining = min(self.call_timeout, self.before_final_query())
        if remaining <= 0:
            raise HyprctlError("Not attempted: the apply deadline was reached")
        return remaining


def helper_deadline(monitor_count: int, call_timeout: float = CALL_TIMEOUT) -> float:
    return max(MIN_DEADLINE, call_timeout * monitor_count + DEADLINE_MARGIN)


# Validation -----------------------------------------------------------------


def validate_fit_mode(fit_mode: object) -> str:
    if isinstance(fit_mode, str) and fit_mode in ALLOWED_FIT_MODES:
        return fit_mode
    allowed = ", ".join(ALLOWED_FIT_MODES)
    if fit_mode in ("stretch", "fit", "fill"):
        raise WallpaperValidationError(
            f"Fit mode '{fit_mode}' is not supported: hyprpaper 0.8.5 passes stretch from its "
            f"IPC to its renderer under a name the renderer does not know and shows cover "
            f"instead. Use one of: {allowed}"
        )
    raise WallpaperValidationError(f"Unknown fit mode {fit_mode!r}. Use one of: {allowed}")


def validate_wallpaper_path(path: object) -> str:
    """Return the canonical path, or raise if hyprctl could not transport it."""
    if not isinstance(path, str) or not path:
        raise WallpaperValidationError("No wallpaper path was given")
    if "\0" in path:
        raise WallpaperValidationError("Wallpaper path contains a NUL character")
    canonical = os.path.realpath(path)
    for candidate in (path, canonical):
        if candidate != candidate.strip():
            raise WallpaperValidationError(
                f"hyprctl cannot apply a path with leading or trailing whitespace: {candidate!r}"
            )
    for char, name in ((",", "a comma"), ("\n", "a newline"), ("\r", "a carriage return")):
        if char in canonical:
            raise WallpaperValidationError(
                f"hyprctl cannot apply a path containing {name}: {canonical!r}"
            )
    if "/instances" in canonical:
        raise WallpaperValidationError(
            f"hyprctl ignores requests containing '/instances': {canonical}"
        )
    try:
        mode = os.stat(canonical).st_mode
    except OSError as error:
        raise WallpaperValidationError(
            f"Cannot read wallpaper {canonical}: {error.strerror}"
        ) from error
    if not stat.S_ISREG(mode):
        raise WallpaperValidationError(f"Not a regular file: {canonical}")
    if not os.access(canonical, os.R_OK):
        raise WallpaperValidationError(f"Wallpaper is not readable: {canonical}")
    return canonical


# hyprctl --------------------------------------------------------------------


# "[hw]" marks hyprwire, which reports only the errno: 111 is ECONNREFUSED, 2 is ENOENT.
_NOT_CONNECTED = re.compile(
    r"\berr: (111|2)\b|failed to connect|couldn't connect|connection refused|no such file",
    re.IGNORECASE,
)
_IPC_PREFIX = re.compile(r"^(\[hw\] err:|can't send:)\s*")


def _describe_ipc_failure(detail: str) -> str:
    """Explain a transport failure; hyprpaper's own answers are returned unchanged."""
    if _NOT_CONNECTED.search(detail):
        return "hyprpaper IPC error: cannot connect to hyprpaper (is it running?)"
    reason, is_transport = _IPC_PREFIX.subn("", detail)
    return f"hyprpaper IPC error: {reason or 'unknown failure'}" if is_transport else detail


def _hyprctl(args: list[str], timeout: float) -> str:
    try:
        done = subprocess.run(
            ["hyprctl", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise HyprctlError(f"hyprctl timed out after {timeout:.1f}s") from error
    except OSError as error:
        raise HyprctlError(f"Could not run hyprctl: {error.strerror or error}") from error
    stdout = os.fsdecode(done.stdout)
    if done.returncode != 0:
        detail = (os.fsdecode(done.stderr).strip() or stdout.strip()).split("\n")[0]
        if args[0] == "hyprpaper":
            detail = _describe_ipc_failure(detail)
        raise HyprctlError(detail or f"hyprctl exited with status {done.returncode}")
    return stdout


def get_monitors(timeout: float = CALL_TIMEOUT) -> list[Monitor]:
    output = _hyprctl(["-j", "monitors"], timeout)
    try:
        return [_parse_monitor(raw) for raw in json.loads(output) if not raw.get("disabled")]
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise HyprctlError("hyprctl returned an unreadable monitor list") from error


def _parse_monitor(raw: dict) -> Monitor:
    width, height, transform = int(raw["width"]), int(raw["height"]), int(raw.get("transform", 0))
    eff_width, eff_height = (height, width) if transform % 2 == 1 else (width, height)
    return Monitor(
        name=str(raw["name"]),
        focused=bool(raw.get("focused", False)),
        width=width,
        height=height,
        scale=float(raw.get("scale", 1.0)),
        transform=transform,
        eff_width=eff_width,
        eff_height=eff_height,
        aspect=round(eff_width / eff_height, 4) if eff_height else 0.0,
    )


def get_active(timeout: float = CALL_TIMEOUT) -> dict[str, str]:
    """Return ``{monitor: canonical_path}``; the path is "" when none is set."""
    active: dict[str, str] = {}
    for line in _hyprctl(["hyprpaper", "listactive"], timeout).split("\n"):
        monitor, separator, path = line.partition(": ")
        if not separator:
            continue
        # hyprctl reports IPC failures as "can't send: ..." or "[hw] err: ..." on the same stream.
        if path and not path.startswith("/"):
            raise HyprctlError(_describe_ipc_failure(line.strip()))
        active[monitor] = os.path.realpath(path) if path else ""
    return active


def observe(budget: Budget) -> dict[str, str] | None:
    """Query listactive once within the deadline, and retry once if time remains."""
    first_timeout = min(budget.call_timeout, max(0.05, budget.deadline - time.monotonic()))
    try:
        return get_active(first_timeout)
    except HyprctlError:
        if budget.before_final_query() <= 0:
            return None
    retry_timeout = min(budget.call_timeout, max(0.05, budget.deadline - time.monotonic()))
    with contextlib.suppress(HyprctlError):
        return get_active(retry_timeout)
    return None


# Changing --------------------------------------------------------------------


def _runtime_dir() -> str:
    # No fallback to /tmp: another user could hold the lock there, and processes
    # that disagree about the directory would not exclude each other.
    path = os.environ.get("XDG_RUNTIME_DIR")
    if not path:
        raise WallpaperError(
            "XDG_RUNTIME_DIR is not set, so wallpaper changes cannot be coordinated. "
            "Run this inside your login session"
        )
    try:
        info = os.stat(path)
    except OSError as error:
        raise WallpaperError(f"Cannot use XDG_RUNTIME_DIR {path}: {error.strerror}") from error
    if not os.path.isabs(path) or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise WallpaperError(f"XDG_RUNTIME_DIR {path} is not a directory owned by you")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise WallpaperError(
            f"XDG_RUNTIME_DIR {path} is writable by other users, so lock files are unsafe"
        )
    return path


@contextlib.contextmanager
def apply_lock(deadline: float) -> Iterator[None]:
    """Hold the cross-process apply lock, or raise once ``deadline`` passes."""
    path = os.path.join(_runtime_dir(), LOCK_NAME)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise WallpaperError(f"Cannot open apply lock {path}: {error.strerror}") from error
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ApplyLockTimeout(
                        "Another wallpaper change is still running; nothing was applied"
                    ) from None
                time.sleep(LOCK_POLL_INTERVAL)
        yield
    finally:
        os.close(fd)


def send_wallpaper(monitor: str, assignment: Assignment, budget: Budget) -> str | None:
    """Send one assignment and return the error text, or None on exit 0."""
    request = f"{monitor}, {assignment.path}, {assignment.fit_mode}"
    try:
        _hyprctl(["hyprpaper", "wallpaper", request], budget.next_call_timeout())
    except HyprctlError as error:
        return str(error)
    return None


_MOVED = ("apply_plan", "apply_wallpapers", "random_planner", "shuffle_planner")


def __getattr__(name: str) -> object:
    # These moved to the coordinator, which imports this module. Their old import path keeps working.
    if name in _MOVED:
        from backend import coordinator

        return getattr(coordinator, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
