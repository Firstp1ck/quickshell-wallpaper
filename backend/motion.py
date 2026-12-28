"""Plays GIFs and videos with the optional gslapper-qsw renderer.

This is the client side for the picker and the CLI. A supervisor process per
Hyprland session owns the renderers, so they outlive their callers. See
backend/motion_supervisor.py.

Callers hold the apply lock around start_motion() and stop_motion(). All
deadlines are absolute time.monotonic() values, which processes share on Linux.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

from backend.media import (
    SQUARE_PIXELS,
    CancelledJobError,
    FileKey,
    file_key,
    run_tool,
    validate_motion,
)
from backend.motion_protocol import (
    CAPABILITIES_FLAG,
    CAPABILITY,
    FIT_OPTIONS,
    LAUNCH_SECONDS,
    MAX_MESSAGE,
    MAX_STAGED,
    MAX_URI_BYTES,
    POLL_SECONDS,
    PROTOCOL,
    RENDERER,
    STOP_SECONDS,
    SUPERVISOR_START_SECONDS,
    MotionError,
    Session,
    check_connector,
    encode,
)
from backend.raster import PROJECT_ROOT, WallpaperError, WallpaperValidationError
from backend.scanner import file_url

__all__ = [
    "CancelledJobError",
    "MotionAssignment",
    "MotionBatch",
    "MotionCapability",
    "MotionError",
    "MotionFile",
    "MotionResult",
    "MotionStatus",
    "motion_capability",
    "motion_status",
    "start_motion",
    "start_seconds",
    "stop_motion",
    "stop_seconds",
    "validate_motion_file",
]

CAPABILITY_TIMEOUT = 2.0
STATUS_TIMEOUT = 2.5
# After the supervisor's own deadline: time for its answer, then for asking again if none came.
ANSWER_GRACE = 1.0
RECONCILE_SECONDS = 4.0
# `quickshell-wallpaper stop` ends every process with this variable, but animations outlive the picker.
PICKER_MARK = "QUICKSHELL_WALLPAPER_START"
# A link, because the AppImage does not contain the guide.
RENDERER_GUIDE = (
    "https://github.com/Firstp1ck/quickshell-wallpaper/blob/main/packaging/gslapper/README.md"
)


@dataclass(frozen=True)
class MotionCapability:
    """Whether motion can be played. ``video_error`` concerns videos only, not GIFs."""

    renderer: str = ""
    error: str = ""
    video_error: str = ""

    @property
    def available(self) -> bool:
        return bool(self.renderer)


@dataclass(frozen=True)
class MotionFile:
    """A file that passed validate_motion_file()."""

    path: str
    kind: str
    fit_mode: str
    key: FileKey


@dataclass(frozen=True)
class MotionAssignment:
    """An app-owned animation. Equality covers what is shown, not which launch shows it."""

    path: str
    kind: str
    fit_mode: str
    # Whether the compositor lists its layer on this monitor only. None if that is not known.
    visible: bool | None = field(default=None, compare=False)
    request: str = field(default="", compare=False)
    # False if it never passed its checks or ended by itself, and only its layer remains.
    # None if the supervisor is too old to tell.
    accepted: bool | None = field(default=None, compare=False)


@dataclass(frozen=True)
class MotionStatus:
    """Animations by monitor. ``running`` is None if unknown and {} if there are none."""

    running: dict[str, MotionAssignment] | None
    error: str = ""
    # Why an animation ended that nobody stopped, until the next change on that monitor.
    ended: dict[str, str] = field(default_factory=dict)
    # Monitors where a renderer that should be gone may still show something, and why.
    unsettled: dict[str, str] = field(default_factory=dict)
    # Whether a monitor that is in neither dict surely shows no animation.
    complete: bool = field(default=True, compare=False)

    @property
    def known(self) -> bool:
        return self.running is not None


@dataclass(frozen=True)
class MotionResult:
    """Outcome for one monitor.

    ``confirmed``: the requested state was observed. ``failed``: it was not, and
    ``current`` is what was observed instead. ``unknown``: nothing was observed,
    so ``current`` being None says nothing.
    """

    monitor: str
    status: str
    previous: MotionAssignment | None = None
    current: MotionAssignment | None = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "confirmed"

    @property
    def changed(self) -> bool:
        return self.status != "unknown" and self.previous != self.current


@dataclass(frozen=True)
class MotionBatch:
    """Results by monitor. ``error`` is a failure that concerned the whole request."""

    results: dict[str, MotionResult]
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and all(result.ok for result in self.results.values())


# Before playback ------------------------------------------------------------


def motion_capability() -> MotionCapability:
    """Look for the renderer. Runs it once with a flag that needs no display."""
    try:
        Session.from_environment()
        renderer = _find_renderer()
    except WallpaperError as error:
        return MotionCapability(error=str(error))
    missing = "" if shutil.which("ffprobe") else "Install ffmpeg to play videos: ffprobe was not found"
    return MotionCapability(renderer, video_error=missing)


def _find_renderer() -> str:
    found = shutil.which(RENDERER)
    if not found:
        raise MotionError(
            f"Animated wallpapers need {RENDERER}, which was not found. "
            f"An unmodified gslapper cannot replace it. See {RENDERER_GUIDE}"
        )
    renderer = os.path.abspath(found)
    try:
        answer = run_tool((renderer, CAPABILITIES_FLAG), CAPABILITY_TIMEOUT, 4096)
    except WallpaperError as error:
        raise MotionError(f"Cannot check {renderer}: {error}") from error
    if answer.returncode != 0 or answer.stdout != CAPABILITY:
        raise MotionError(
            f"{renderer} is not a compatible build: it does not report "
            f"{CAPABILITY.decode().strip()}. See {RENDERER_GUIDE}"
        )
    return renderer


def validate_motion_file(
    path: object, fit_mode: object, timeout: float, is_cancelled: Callable[[], bool] | None = None
) -> MotionFile:
    """Check a GIF or video right before it is played.

    Raises what backend.media.validate_motion() raises, so MediaUnavailableError
    still tells a file that cannot be checked from an unusable one.
    """
    if not isinstance(fit_mode, str) or fit_mode not in FIT_OPTIONS:
        raise WallpaperValidationError(
            f"GIFs and videos do not support the fit mode {fit_mode!r}. "
            f"Use one of: {', '.join(FIT_OPTIONS)}"
        )
    if not isinstance(path, str) or not path or "\0" in path:
        raise WallpaperValidationError("No usable wallpaper path was given")
    canonical = os.path.realpath(path)
    name = os.path.basename(canonical)
    try:
        canonical.encode("utf-8")
    except UnicodeEncodeError as error:
        raise WallpaperValidationError(
            f"gSlapper cannot play a file whose path is not valid UTF-8: {canonical!r}"
        ) from error
    if (size := len(file_url(canonical))) > MAX_URI_BYTES:
        raise WallpaperValidationError(
            f"The path of {name} is too long for gSlapper: {size} bytes when encoded, "
            f"and at most {MAX_URI_BYTES} are possible"
        )
    key = _file_key(canonical)
    options = {} if is_cancelled is None else {"is_cancelled": is_cancelled}
    check = validate_motion(canonical, timeout, **options)
    problems = []
    if check.info.rotation:
        problems.append(f"it is rotated by {check.info.rotation}°")
    if check.info.mirrored:
        problems.append("it is mirrored")
    if check.info.sample_aspect != SQUARE_PIXELS:
        problems.append(f"its pixels are not square ({check.info.sample_aspect})")
    if problems:
        raise WallpaperValidationError(
            f"gSlapper would show {name} incorrectly: {' and '.join(problems)}"
        )
    return MotionFile(canonical, check.kind, fit_mode, key)


def _file_key(path: str) -> FileKey:
    try:
        return file_key(path, os.stat(path))
    except OSError as error:
        raise WallpaperValidationError(f"Cannot read {path}: {error.strerror}") from error


# Status, start and stop -----------------------------------------------------


def start_seconds(monitor_count: int) -> float:
    """Time start_motion() needs at most, without validation and the apply lock."""
    rounds = -(-monitor_count // MAX_STAGED)
    return (
        STATUS_TIMEOUT
        + SUPERVISOR_START_SECONDS
        + rounds * (LAUNCH_SECONDS + STOP_SECONDS)
        + RECONCILE_SECONDS
    )


def stop_seconds() -> float:
    """Time stop_motion() needs at most, for any number of monitors."""
    return STATUS_TIMEOUT + STOP_SECONDS + RECONCILE_SECONDS


def motion_status(deadline: float | None = None) -> MotionStatus:
    """Return what is playing. Never raises, and never starts a supervisor."""
    return _status(time.monotonic() + STATUS_TIMEOUT if deadline is None else deadline)


def start_motion(
    files: Mapping[str, MotionFile], renderer: str, deadline: float
) -> MotionBatch:
    """Play one file per monitor, each replacing what plays there now.

    ``renderer`` comes from motion_capability(). A monitor keeps its animation
    if the new one cannot be verified. Failures of single monitors do not affect
    the others. Never raises WallpaperError, and changes nothing after it returns.
    """
    before = _status(min(deadline, time.monotonic() + STATUS_TIMEOUT))
    request = uuid.uuid4().hex
    try:
        targets = []
        for monitor, file in files.items():
            targets.append(
                {
                    "monitor": check_connector(monitor),
                    "path": file.path,
                    "kind": file.kind,
                    "fit_mode": file.fit_mode,
                    # Compared right before the launch, which can be long after this.
                    "identity": file.key,
                }
            )
        message = {
            "op": "start",
            "protocol": PROTOCOL,
            "request": request,
            "renderer": renderer,
            "deadline": deadline - RECONCILE_SECONDS,
            "targets": targets,
        }
        reply = _start(message, deadline - RECONCILE_SECONDS)
    except WallpaperError as error:
        after = _status(deadline, settle=True)
        return _batch(files, request, before, after, {}, str(error))
    before = _complete(before, reply)
    return _batch(files, request, before, _parse_status(reply), reply.get("errors", {}), "")


def stop_motion(monitors: Iterable[str] | None, deadline: float) -> MotionBatch:
    """Stop the app-owned animations of these monitors, or all of them for None.

    A monitor without one counts as confirmed. Never raises WallpaperError, and
    ends nothing after it returns.
    """
    before = _status(min(deadline, time.monotonic() + STATUS_TIMEOUT))
    names = None if monitors is None else list(monitors)
    message = {
        "op": "stop",
        "protocol": PROTOCOL,
        "monitors": names,
        "deadline": deadline - RECONCILE_SECONDS,
    }
    errors: Mapping[str, str] = {}
    failure = ""
    try:
        session = Session.from_environment()
        reply = _exchange(session, message, deadline - RECONCILE_SECONDS + ANSWER_GRACE)
        if reply is not None:
            # Every version reports in `errors` what it could not remove.
            after = replace(_parse_status(reply), complete=True)
            errors = reply.get("errors", {})
            before = _complete(before, reply)
        elif before.running == {} and before.complete and not before.unsettled:
            after = before
        else:
            raise MotionError("The animation process ended before it confirmed the removal")
    except WallpaperError as error:
        failure = str(error)
        after = _status(deadline, settle=True)
    if names is None:
        names = list(
            {
                **(before.running or {}),
                **before.unsettled,
                **(after.running or {}),
                **after.unsettled,
                **errors,
            }
        )
    return _batch(names, None, before, after, errors, failure)


def _batch(
    monitors: Iterable[str],
    request: str | None,
    before: MotionStatus,
    after: MotionStatus,
    errors: Mapping[str, str],
    failure: str,
) -> MotionBatch:
    """Judge each monitor by what was observed. ``request`` is None for a stop."""
    results = {}
    for monitor in monitors:
        previous = (before.running or {}).get(monitor)
        if previous is not None and previous.accepted is False:
            # Nobody wants that back, so it is nothing that this change replaced.
            previous = None
        if after.running is None:
            reason = errors.get(monitor) or failure or after.error
            results[monitor] = MotionResult(monitor, "unknown", previous, error=reason)
            continue
        current = after.running.get(monitor)
        unsettled = after.unsettled.get(monitor, "")
        if current is None:
            unobserved = bool(unsettled) or not (
                after.complete or _shows_nothing(before, monitor)
            )
        else:
            unobserved = current.visible is None
        if unobserved and (unsettled or request is None):
            reason = errors.get(monitor) or failure or unsettled or after.error
            results[monitor] = MotionResult(monitor, "unknown", previous, error=reason)
            continue
        if request is None:
            reached = current is None
        else:
            reached = current is not None and current.request == request and current.visible is True
        if reached and not unsettled and not errors.get(monitor):
            results[monitor] = MotionResult(monitor, "confirmed", previous, current)
            continue
        reason = (
            errors.get(monitor)
            or failure
            or unsettled
            or after.ended.get(monitor)
            or after.error
            or "The animation is not shown as requested"
        )
        results[monitor] = MotionResult(monitor, "failed", previous, current, reason)
    # A lost answer does not matter if asking again showed that everything was done.
    if results and all(result.ok for result in results.values()):
        failure = ""
    return MotionBatch(results, failure)


def _shows_nothing(status: MotionStatus, monitor: str) -> bool:
    return (
        status.running is not None
        and status.complete
        and monitor not in status.running
        and monitor not in status.unsettled
    )


def _status(deadline: float, settle: bool = False) -> MotionStatus:
    """With ``settle``, wait until the supervisor has finished or undone earlier requests."""
    try:
        session = Session.from_environment()
        reply = _exchange(session, {"op": "status", "protocol": PROTOCOL, "settle": settle}, deadline)
    except WallpaperError as error:
        return MotionStatus(None, str(error))
    # Without a supervisor there are no animations, because they cannot outlive it. If it ended
    # during a request, though, nobody saw their last pictures disappear.
    return MotionStatus({}, complete=not settle) if reply is None else _parse_status(reply)


def _parse_status(reply: dict) -> MotionStatus:
    # Another version may have written this, so unknown fields are ignored.
    try:
        return MotionStatus(
            _parse_animations(reply["running"]),
            reply.get("error", ""),
            dict(reply.get("ended", {})),
            dict(reply.get("unsettled", {})),
            # Protocol 1 forgets a renderer once it was reaped, before its layer is gone.
            complete="unsettled" in reply,
        )
    except (KeyError, TypeError, ValueError):
        reason = reply.get("error") or "The animation process sent an unreadable answer"
        return MotionStatus(None, str(reason))


def _parse_animations(items: list[dict]) -> dict[str, MotionAssignment]:
    return {
        item["monitor"]: MotionAssignment(
            item["path"],
            item["kind"],
            item["fit_mode"],
            item.get("visible"),
            item.get("request", ""),
            item.get("accepted"),
        )
        for item in items
    }


def _complete(before: MotionStatus, reply: dict) -> MotionStatus:
    """Correct a look before a change, where it was in doubt, by what the reply says was playing.

    Supervisors before this field do not say it, so then the look stays as it was.
    """
    if "previous" not in reply:
        return before
    try:
        previous = _parse_animations(reply["previous"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return before
    if before.running is None:
        # Covers only what the change concerned.
        return MotionStatus(previous, complete=False)
    # There the look can name a candidate that was never accepted but could not be removed.
    settled = {m: item for m, item in before.running.items() if m not in before.unsettled}
    return replace(before, running=previous | settled)


# Supervisor -----------------------------------------------------------------


def _start(message: dict, deadline: float) -> dict:
    session = Session.from_environment()
    for _attempt in range(2):
        started = min(deadline, time.monotonic() + SUPERVISOR_START_SECONDS)
        connection = session.connect(started)
        if connection is None:
            _launch_supervisor(started)
            connection = session.connect(started)
        if connection is None:
            raise MotionError("The animation process ended right after it started")
        reply = _converse(connection, message, deadline + ANSWER_GRACE)
        if not reply.get("retiring"):
            break
        # An idle supervisor of another version makes room for ours.
        while session.is_supervised() and time.monotonic() < deadline:
            time.sleep(POLL_SECONDS)
    if reply.get("rejected"):
        raise MotionError(str(reply.get("error")))
    return reply


def _launch_supervisor(deadline: float) -> None:
    """Start a supervisor and return once it, or a concurrent one, accepts requests."""
    if time.monotonic() >= deadline:
        raise MotionError("Not attempted: the deadline was reached")
    environment = {name: value for name, value in os.environ.items() if name != PICKER_MARK}
    try:
        # The launched process sets everything up, reports errors, and leaves a detached child behind.
        done = subprocess.run(
            (sys.executable, "-B", "-m", "backend.motion_supervisor"),
            cwd=PROJECT_ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=max(POLL_SECONDS, deadline - time.monotonic()),
            start_new_session=True,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise MotionError("The animation process did not start in time") from error
    except OSError as error:
        raise MotionError(f"Could not start the animation process: {error}") from error
    if done.returncode != 0:
        lines = os.fsdecode(done.stderr).strip().split("\n")
        raise MotionError(f"Could not start the animation process: {lines[-1] or 'it crashed'}")


def _exchange(session: Session, message: dict, deadline: float) -> dict | None:
    """Send a request, or return None if no supervisor runs."""
    connection = session.connect(deadline)
    return None if connection is None else _converse(connection, message, deadline)


def _converse(connection: socket.socket, message: dict, deadline: float) -> dict:
    # Closing the connection withdraws everything the supervisor has not done yet.
    answer = bytearray()
    with connection:
        try:
            # `deadline` includes time for the answer. A change must not begin that late.
            if time.monotonic() >= message.get("deadline", math.inf):
                raise MotionError("Not attempted: the deadline was reached")
            connection.settimeout(max(POLL_SECONDS, deadline - time.monotonic()))
            connection.sendall(encode(message))
            while not answer.endswith(b"\n"):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                connection.settimeout(remaining)
                data = connection.recv(65536)
                if not data or len(answer) + len(data) > MAX_MESSAGE:
                    raise MotionError("The animation process ended without an answer")
                answer += data
            reply = json.loads(answer)
        except TimeoutError as error:
            raise MotionError("The animation process did not answer in time") from error
        except (OSError, ValueError) as error:
            raise MotionError(f"Lost the animation process: {error}") from error
    if not isinstance(reply, dict):
        raise MotionError("The animation process sent an unreadable answer")
    return reply
