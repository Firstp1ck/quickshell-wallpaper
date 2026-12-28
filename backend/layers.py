"""What each monitor shows: a hyprpaper still, and perhaps an animation above it.

gSlapper draws on the ``bottom`` layer and hyprpaper on ``background``, so an
animation always covers the still, also when hyprpaper is changed meanwhile. The
animation's end reveals whatever still is there by then.

Also holds the time limits of actions that involve animations.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field

from backend import motion
from backend.hyprpaper import (
    CALL_TIMEOUT,
    Budget,
    HyprctlError,
    get_active,
    helper_deadline,
    observe,
)
from backend.media import PROBE_TIMEOUT
from backend.motion import MotionAssignment, MotionStatus
from backend.motion_protocol import Session
from backend.raster import WallpaperError

MOTION_QUERY_SECONDS = 2.5
CAPABILITY_SECONDS = 2.5
MOTION_LOCK_SECONDS = 5.0
# Checking the first file, and each further one of a shuffle.
CHECK_SECONDS = PROBE_TIMEOUT
FURTHER_CHECK_SECONDS = 2.0
RUNTIME_PREFIX = "qsw-motion-"


@dataclass(frozen=True)
class Observation:
    """Stills and animations read at one point.

    ``stills`` is None if hyprpaper could not be asked and ``still_error`` says why.
    ``recalled`` holds animations that were learned about only afterwards.
    """

    stills: dict[str, str] | None = None
    motion: MotionStatus = field(default_factory=lambda: MotionStatus(None))
    still_error: str = ""
    recalled: dict[str, MotionAssignment] = field(default_factory=dict)

    def still(self, monitor: str) -> str | None:
        """The path hyprpaper reports, "" for none, or None if unknown."""
        return None if self.stills is None else self.stills.get(monitor, "")

    def doubt(self, monitor: str) -> str:
        """Why it is unknown whether an animation is shown here, or "" if it is known."""
        if monitor in self.recalled:
            return ""
        if not self.motion.known:
            return self.motion.error or "The animation process did not answer"
        return self._unsettled.get(monitor, "")

    @property
    def _unsettled(self) -> dict[str, str]:
        # getattr, because the field came after the first version of MotionStatus.
        return getattr(self.motion, "unsettled", {})

    def animation(self, monitor: str) -> MotionAssignment | None:
        """The animation the app runs here. None also stands for an unknown state, see doubt()."""
        if monitor in self.recalled:
            return self.recalled[monitor]
        return None if self.doubt(monitor) else self.motion.running.get(monitor)

    def shown(self, monitor: str) -> str | None:
        """The path of what is visible, "" for no wallpaper, or None if unknown."""
        if self.doubt(monitor):
            return None
        animation = self.animation(monitor)
        if animation is None or animation.visible is False:
            return self.still(monitor)
        return animation.path if animation.visible else None

    def active(self) -> dict[str, str] | None:
        """Visible paths; None if nothing is known, and unknown monitors are left out."""
        if not self.motion.known or (self.stills is None and not self.motion.running):
            return None
        names = dict.fromkeys([*(self.stills or {}), *self.motion.running])
        return {name: path for name in names if (path := self.shown(name)) is not None}

    def animations(self) -> dict[str, str | None] | None:
        """Paths of the animations, None for a monitor that is unknown and for no answer at all.

        A monitor that is left out has no animation, so unknown ones must be listed.
        """
        if not self.motion.known:
            return None
        playing = {monitor: item.path for monitor, item in self.motion.running.items()}
        return playing | dict.fromkeys(self._unsettled)

    def motion_error(self) -> str:
        """Everything that keeps the state of the animations from being known."""
        unsettled = self._unsettled
        return "; ".join(
            [*filter(None, [self.motion.error]), *(f"{name}: {why}" for name, why in unsettled.items())]
        )


def observe_motion(deadline: float | None = None) -> MotionStatus:
    now = time.monotonic()
    limit = now + MOTION_QUERY_SECONDS
    if deadline is not None:
        limit = min(limit, max(now + 0.2, deadline))
    try:
        Session.from_environment()
    except WallpaperError as error:
        # Stills also work from places such as a timer that lacks WAYLAND_DISPLAY. Nothing can
        # play for an environment without a session, unless another one started it.
        return MotionStatus(None, str(error)) if _is_any_supervised() else MotionStatus({})
    return motion.motion_status(limit)


def _is_any_supervised() -> bool:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    try:
        with os.scandir(runtime or os.devnull) as entries:
            found = [entry.path for entry in entries if entry.name.startswith(RUNTIME_PREFIX)]
        return any(Session(path, "", "").is_supervised() for path in found)
    except OSError:
        return False
    except WallpaperError:
        # The lock exists but cannot be checked, so there may be a supervisor.
        return True


def observe_all(budget: Budget) -> Observation:
    """Read both layers after an action, within its deadline."""
    # An animation process that hangs must not use up the time for hyprpaper.
    status = observe_motion(budget.deadline - budget.call_timeout)
    return Observation(observe(budget), status)


def observe_now() -> Observation:
    """Read both layers for the picker's state."""
    status = observe_motion()
    try:
        return Observation(get_active(), status)
    except HyprctlError as error:
        return Observation(None, status, str(error))


# Time limits ----------------------------------------------------------------


def change_seconds(monitor_count: int, call_timeout: float) -> float:
    """Time from the first change to the last observation, if stills and animations mix."""
    # Each still can need a look right before it is written, and the look between
    # the stills and the end of the animations can be repeated once.
    stills = call_timeout * (2 * monitor_count + 2)
    final = MOTION_QUERY_SECONDS + 2 * call_timeout
    return stills + motion.stop_seconds() + motion.start_seconds(monitor_count) + final


def motion_seconds(monitor_count: int, call_timeout: float) -> float:
    """Upper limit of an action that starts or stops animations."""
    queries = 3 * call_timeout + MOTION_QUERY_SECONDS + CAPABILITY_SECONDS
    checks = CHECK_SECONDS + FURTHER_CHECK_SECONDS * max(0, monitor_count - 1)
    return max(
        helper_deadline(monitor_count, call_timeout),
        MOTION_LOCK_SECONDS + queries + checks + change_seconds(monitor_count, call_timeout),
    )


def motion_timeout_ms(monitor_count: int) -> int:
    return math.ceil(motion_seconds(max(1, monitor_count), CALL_TIMEOUT) * 1000)


def allow_motion(budget: Budget) -> None:
    budget.allow(motion_seconds)


def involves_motion(budget: Budget) -> bool:
    return budget.limit is motion_seconds


def check_deadline(budget: Budget) -> float:
    """When checking files must end, so that the changes themselves still fit."""
    if involves_motion(budget):
        return budget.deadline - change_seconds(budget.monitor_count, budget.call_timeout)
    return budget.deadline - budget.call_timeout


def lock_deadline(budget: Budget) -> float:
    if not involves_motion(budget):
        return budget.deadline - budget.call_timeout
    # Files may have been checked already, so only the queries have to fit after the wait.
    return check_deadline(budget) - 3 * budget.call_timeout - MOTION_QUERY_SECONDS
